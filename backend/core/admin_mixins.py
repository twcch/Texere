"""後台共用的規則：唯讀資料表的權限，以及修改時只寫回改過的欄位；只放跨 app 都用得到的。"""
from django import forms
from django.contrib import admin
from django.db import models

from .form_fields import PlainTextField


class ReadOnlyAdmin(admin.ModelAdmin):
    """由程式寫入、後台只能查閱的資料表：稽核紀錄、帳本與追蹤紀錄。

    能在後台改的稽核紀錄不叫稽核紀錄，帳務更正也要另外記一筆，所以新增、修改、刪除
    與批次動作一律關掉；稽核紀錄要控制量，請用保留天數與清除指令。
    規則只寫在這裡，新的唯讀表不會漏抄其中一條。
    """

    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class OriginalValueBoundField(forms.BoundField):
    """「有沒有改過」以打開頁面當時的原值為準；表單有錯而重新顯示時，隱藏的原值沿用第一次的那一份。

    Django 只認得名稱剛好是「initial-欄位」的隱藏值；日期時間拆成兩格（_0、_1），它會誤把剛送出的新值當成
    原值，管理員改正別的錯誤再送出時，日期就被當成沒改過而默默丟掉。

    部署前就打開的頁面沒有隱藏的原值，改和資料庫現在的值比（Django 原本的作法）。不這樣的話原值會當成空白，
    取消勾選「啟用」、清空群組都算成沒改過：畫面顯示已修改，實際沒有存。
    """

    def _page_has_original(self):
        widget = self.field.hidden_widget()
        return not widget.value_omitted_from_data(self.form.data, self.form.files, self.html_initial_name)

    def as_hidden(self, attrs=None, only_initial=False):
        if not (only_initial and self.form.is_bound):
            return super().as_hidden(attrs, only_initial=only_initial)
        widget = self.field.hidden_widget()
        if self._page_has_original():
            value = self.form._widget_data_value(widget, self.html_initial_name)
        else:
            value = self.field.prepare_value(self.initial)
        return widget.render(self.html_initial_name, value, {"id": self.html_initial_id}, self.form.renderer)

    def _has_changed(self):
        return super()._has_changed() if self._page_has_original() else self.field.has_changed(self.initial, self.data)


class OriginalChoicesInput(forms.HiddenInput):
    """多選欄位的原值收成一格：一個選項一格的話，出場數百章的角色會超過單次送出的欄位數上限。"""

    def format_value(self, value):
        return ",".join(map(str, value or ()))

    def value_from_datadict(self, data, files, name):
        return [pk for pk in data.get(name, "").split(",") if pk]


class SaveChangedFieldsMixin:
    """修改既有資料時只寫這位管理員真的改過的欄位；自動更新的時間照舊更新。

    Django 後台預設整列寫回：打開編輯頁之後才發生的扣點、付款入帳、新生成的正文與 AI 註記，
    都會被頁面上的舊值蓋掉。會員、串流與背景流程也在寫的資料表一律用這個。
    """

    # 改了左邊的欄位，右邊的也要一起寫；值由各後台的 save_model 先設好。
    linked_fields: dict[str, tuple[str, ...]] = {}

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """有沒有改過，要和「打開頁面當時」比，不是和資料庫現在的值比：頁面另帶一份隱藏的原值。

        瀏覽器把長文的換行送成 CRLF，先統一成 LF，多段文字才不會原封不動也算改過；頭尾的空行與縮排照樣保留。
        """
        if not isinstance(db_field, models.FileField):
            kwargs.setdefault("show_hidden_initial", True)
        if isinstance(db_field, models.TextField):
            kwargs.setdefault("form_class", PlainTextField)
            kwargs.setdefault("strip", False)
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is not None and field.show_hidden_initial:   # 選單欄位不收 bound_field_class 參數，建好才指定
            field.bound_field_class = OriginalValueBoundField
        if isinstance(field, forms.ModelMultipleChoiceField):
            field.hidden_widget = OriginalChoicesInput
        return field

    def save_model(self, request, obj, form, change):
        if not change:
            super().save_model(request, obj, form, change)
            return
        changed = set(form.changed_data)
        for field, linked in self.linked_fields.items():
            if field in changed:
                changed.update(linked)
        obj.save(update_fields=[
            field.name for field in obj._meta.concrete_fields
            if field.name in changed or getattr(field, "auto_now", False)
        ])

    def save_related(self, request, form, formsets, change):
        """多對多由表單整組寫回，沒動過的先拿掉。"""
        if change:
            for field in form.instance._meta.many_to_many:
                if field.name not in form.changed_data:
                    form.cleaned_data.pop(field.name, None)
        super().save_related(request, form, formsets, change)
