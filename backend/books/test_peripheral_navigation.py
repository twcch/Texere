"""周邊頁延續探索及穩定原章；每次重查資格，POST不改既有服務契約。"""
import html
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from .models import AuthorFollow, Book, Chapter, Genre


class Links(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.urls = []
        self.feed(content.decode())

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.urls.append(dict(attrs).get('href', ''))


class PeripheralNavigationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(username='journey-author', birth_date='1990-01-01')
        self.reader = User.objects.create_user(username='journey-reader', birth_date='1990-01-01')
        self.book = Book.objects.create(owner=self.author, title='原作品', is_public=True)
        self.first = self.chapter(self.book, 1)
        self.second = self.chapter(self.book, 2)
        self.other = Book.objects.create(owner=self.author, title='另一作品', is_public=True)
        self.chapter(self.other, 1)
        self.source = '/books/?sort=length&page=2'
        self.params = {'return_to': self.source, 'return_book': self.book.pk, 'return_chapter': self.second.pk}
        self.author_url = reverse('books:author_detail', args=[self.author.pk])

    def chapter(self, book, order):
        return Chapter.objects.create(book=book, order=order, title=f'草稿{order}', status='done', content='不可公開草稿',
                                      published_title=f'發布{order}', published_content='合法公開正文', published_at=timezone.now())

    def assert_context(self, url):
        response = self.client.get(url, self.params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(parse_qs(urlsplit(response.context['journey_back_url']).query), {'return_to': [self.source]})
        self.assertEqual(urlsplit(response.context['journey_back_url']).path,
                         reverse('books:reader_chapter', args=[self.book.pk, 2]))
        self.assertContains(response, '返回原閱讀章節')
        self.assertNotContains(response, '不可公開草稿')
        return response

    def test_author_and_cross_book_preserve_original_stable_task(self):
        author = self.assert_context(self.author_url)
        links = Links(author.content).urls
        next_book = next(url for url in links if urlsplit(url).path == reverse('books:book_detail', args=[self.other.pk]))
        query = parse_qs(urlsplit(next_book).query)
        self.assertEqual(query['return_book'], [str(self.book.pk)])
        self.assertEqual(query['return_chapter'], [str(self.second.pk)])
        response = self.client.get(next_book)
        self.assertEqual(parse_qs(response.context['journey_query'])['return_book'], [str(self.book.pk)])

    def test_reader_and_overview_seed_peripheral_links_without_changing_main_catalog_urls(self):
        reader = self.client.get(reverse('books:reader_chapter', args=[self.book.pk, 2]), {'return_to': self.source})
        url = next(url for url in Links(reader.content).urls if urlsplit(url).path == self.author_url)
        self.assertEqual(parse_qs(urlsplit(url).query)['return_chapter'], [str(self.second.pk)])
        overview = self.client.get(reverse('books:book_detail', args=[self.book.pk]), {'return_to': self.source})
        author = next(url for url in Links(overview.content).urls if urlsplit(url).path == self.author_url)
        response = self.client.get(author)
        back = next(url for url in Links(response.content).urls if urlsplit(url).path == reverse('books:book_detail', args=[self.book.pk]))
        returned = self.client.get(back)
        self.assertEqual(returned.context['reader_return_url'], self.source)

    def test_reordering_and_deleted_unpublished_or_cross_book_origin_recheck_metadata(self):
        self.first.order = 3
        self.first.save(update_fields=['order'])
        self.second.order = 1
        self.second.save(update_fields=['order'])
        response = self.client.get(self.author_url, self.params)
        self.assertEqual(urlsplit(response.context['journey_back_url']).path,
                         reverse('books:reader_chapter', args=[self.book.pk, 1]))
        for changes in [{'return_chapter': self.chapter(self.other, 2).pk}, {'return_chapter': 999999}]:
            response = self.client.get(self.author_url, {**self.params, **changes})
            self.assertEqual(response.context['journey_back_url'], '')
        Chapter.objects.filter(pk=self.second.pk).update(published_at=None)
        self.assertEqual(self.client.get(self.author_url, self.params).context['journey_back_url'], '')

    def test_private_inactive_underage_and_external_sources_are_not_carried(self):
        for values in [{'is_public': False}, {'genre': Genre.objects.create(name='限制類', is_age_restricted=True)}]:
            original = Book.objects.create(owner=self.author, title='秘密原作', **values)
            chapter = self.chapter(original, 1)
            response = self.client.get(self.author_url, {**self.params, 'return_book': original.pk, 'return_chapter': chapter.pk})
            self.assertEqual(response.context['journey_back_url'], '')
            self.assertNotContains(response, original.title)
        for source in ['https://evil.example/', '//evil.example/', '/login/', '/books/#fragment', '/books/\\x']:
            response = self.client.get(self.author_url, {**self.params, 'return_to': source})
            self.assertEqual(response.context['journey_source_url'], '')
        self.client.force_login(self.reader)
        response = self.client.get(self.author_url, self.params)
        back_url = response.context['journey_back_url']
        # 返回連結只帶穩定 ID；閱讀頁照常授權，只給發布版本。
        target = self.client.get(back_url)
        self.assertEqual(target.context['chapter'].pk, self.second.pk)
        self.assertContains(target, '合法公開正文')
        self.assertNotContains(target, '不可公開草稿')
        # 會員資格也每次重查：原作品改列限制級後，未滿 20 歲不再取得返回連結，直接開啟舊連結也被擋下。
        User.objects.filter(pk=self.reader.pk).update(birth_date='2015-01-01')
        Book.objects.filter(pk=self.book.pk).update(genre=Genre.objects.create(name='改列限制類', is_age_restricted=True))
        response = self.client.get(self.author_url, self.params)
        self.assertEqual(response.context['journey_back_url'], '')
        self.assertNotContains(response, self.book.title)
        self.assertEqual(self.client.get(back_url).status_code, 403)

    def test_follow_form_validation_success_and_external_next_keep_service_contract(self):
        self.client.force_login(self.reader)
        page = self.client.get(self.author_url, self.params)
        next_url = html.unescape(re.search(r'name="next" value="([^"]+)"', page.content.decode()).group(1))
        self.assertEqual(parse_qs(urlsplit(next_url).query)['return_chapter'], [str(self.second.pk)])
        follow_url = reverse('books:author_follow', args=[self.author.pk])
        self.assertEqual(self.client.post(follow_url, {'following': '2', 'next': next_url}).status_code, 400)
        self.assertFalse(AuthorFollow.objects.exists())
        response = self.client.post(follow_url, {'following': '1', 'next': next_url})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(response.url).query)['return_to'], [self.source])
        self.assertTrue(AuthorFollow.objects.filter(user=self.reader, author=self.author).exists())
        returned = self.client.get(response.url)
        self.assertEqual(urlsplit(returned.context['journey_back_url']).path,
                         reverse('books:reader_chapter', args=[self.book.pk, 2]))
        response = self.client.post(follow_url, {'following': '0', 'next': 'https://evil.example/'})
        self.assertEqual(response.url, self.author_url)
        self.assertFalse(AuthorFollow.objects.exists())

    def test_author_pagination_carries_the_same_origin(self):
        for i in range(11):
            book = Book.objects.create(owner=self.author, title=f'分頁作品{i}', is_public=True)
            self.chapter(book, 1)
        response = self.client.get(self.author_url, self.params)
        self.assertEqual(response.status_code, 200)
        page_two = [link for link in Links(response.content).urls
                    if urlsplit(link).path in {'', self.author_url}
                    and parse_qs(urlsplit(link).query).get('page') == ['2']]
        self.assertTrue(page_two)
        for link in page_two:
            self.assertEqual(parse_qs(urlsplit(link).query)['return_chapter'], [str(self.second.pk)])
            self.assertEqual(parse_qs(urlsplit(link).query)['return_to'], [self.source])
            self.assertEqual(self.client.get(link).status_code, 200)
