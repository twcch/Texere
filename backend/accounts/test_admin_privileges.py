"""後台的權限邊界：有「會員」修改權限的一般 staff 不能替自己或別人加權限、不能動 superuser。"""
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from core.testing import FormValues

from .models import User


def staff_with(*codenames):
    user = User.objects.create_user("ops-staff", password="ops-password-1234", is_staff=True, birth_date="1990-01-01")
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    return user


class UserAdminPrivilegeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.root = User.objects.create_superuser("root", password="root-password-1234", birth_date="1990-01-01")
        self.staff = staff_with("view_user", "change_user", "add_user")
        self.member = User.objects.create_user("member", password="member-password-1234", birth_date="1990-01-01")
        self.other_staff = User.objects.create_user("other-staff", is_staff=True, birth_date="1990-01-01")
        self.client.force_login(self.staff)

    def change_url(self, user):
        return reverse("admin:accounts_user_change", args=[user.pk])

    def form_values(self, user):
        parser = FormValues()
        parser.feed(self.client.get(self.change_url(user)).content.decode())
        return parser.values

    def post_change(self, user, base=None, **fields):
        data = dict(base or {"username": user.username, "email": user.email, "is_active": "on"})
        data.update(fields)
        data["_save"] = "儲存"
        return self.client.post(self.change_url(user), data)

    def test_staff_cannot_grant_themselves_superuser_or_permissions(self):
        response = self.client.get(self.change_url(self.staff))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="is_superuser"')
        self.assertNotContains(response, 'name="user_permissions"')
        response = self.post_change(
            self.staff, base=self.form_values(self.staff), is_superuser="on", is_staff="on",
            groups=[Group.objects.create(name="admins").pk],
            user_permissions=[Permission.objects.get(codename="delete_user").pk],
        )
        self.assertEqual(response.status_code, 302)
        self.staff.refresh_from_db()
        self.assertFalse(self.staff.is_superuser)
        self.assertFalse(self.staff.groups.exists())
        self.assertFalse(self.staff.user_permissions.filter(codename="delete_user").exists())

    def test_staff_cannot_open_or_change_a_superuser_or_another_staff(self):
        self.assertEqual(self.client.get(self.change_url(self.root)).status_code, 403)
        response = self.client.get(self.change_url(self.other_staff))
        self.assertEqual(response.status_code, 200)   # 只能看，唯讀
        self.assertNotContains(response, 'name="is_active"')
        for target in (self.root, self.other_staff):
            with self.subTest(target=target.username):
                self.assertEqual(self.post_change(target, is_active="").status_code, 403)
                password_url = reverse("admin:auth_user_password_change", args=[target.pk])
                response = self.client.post(password_url, {"password1": "hijack-me-1234", "password2": "hijack-me-1234"})
                self.assertEqual(response.status_code, 403)
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password("root-password-1234"))
        self.assertTrue(self.root.is_active)

    def test_staff_can_still_edit_ordinary_members_but_not_promote_them(self):
        response = self.post_change(
            self.member, base=self.form_values(self.member), pen_name="新筆名", is_staff="on", is_superuser="on",
        )
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.pen_name, "新筆名")
        self.assertFalse(self.member.is_staff)
        self.assertFalse(self.member.is_superuser)

    def test_superuser_keeps_full_control(self):
        self.client.force_login(self.root)
        response = self.client.get(self.change_url(self.member))
        self.assertContains(response, 'name="is_superuser"')
        self.assertEqual(self.client.get(self.change_url(self.other_staff)).status_code, 200)


class GroupAdminPrivilegeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.group = Group.objects.create(name="營運")
        self.staff = staff_with("view_group", "change_group", "add_group", "delete_group")
        self.staff.groups.add(self.group)
        self.client.force_login(self.staff)

    def test_staff_cannot_change_groups_even_with_group_permissions(self):
        url = reverse("admin:auth_group_change", args=[self.group.pk])
        self.assertEqual(self.client.get(url).status_code, 200)   # 可以看
        response = self.client.post(url, {
            "name": "營運", "permissions": [Permission.objects.get(codename="change_user").pk], "_save": "儲存",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.group.permissions.exists())
        self.assertEqual(self.client.get(reverse("admin:auth_group_add")).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:auth_group_delete", args=[self.group.pk]), {"post": "yes"}).status_code, 403)

    def test_superuser_can_change_groups(self):
        self.client.force_login(User.objects.create_superuser("root", birth_date="1990-01-01"))
        self.assertEqual(self.client.get(reverse("admin:auth_group_change", args=[self.group.pk])).status_code, 200)
