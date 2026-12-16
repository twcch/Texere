"""頁面的授權 context 已準備好後才組成 SEO 資料。"""
from django import template

from core.seo import prepare_seo

register = template.Library()


@register.simple_tag(takes_context=True)
def seo_setup(context):
    return prepare_seo(context)
