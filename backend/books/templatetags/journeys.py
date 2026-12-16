"""模板連結不自行拼裝未驗證的返回網址。"""
from urllib.parse import urlencode

from django import template
from django.urls import reverse

from books.navigation import append_journey, reader_return_url

register = template.Library()


@register.simple_tag(takes_context=True)
def journey_link(context, name, *args):
    query = context.get("journey_query", "")
    request = context.get("request")
    if not query and request and name == "books:author_detail":
        source = reader_return_url(request.get_full_path())
        query = urlencode({"return_to": source}) if source else ""
    return append_journey(reverse(name, args=args), query)
