"""正式模板廣告入口：{% adsense_setup as adsense %} 與 {% ad_slot 'home_banner' %}。"""
from django import template

from advertising.rendering import prepare_ads

register = template.Library()


@register.simple_tag(takes_context=True)
def adsense_setup(context):
    return prepare_ads(context)


@register.inclusion_tag("partials/ad_slot.html", takes_context=True)
def ad_slot(context, slot):
    return {"ad": prepare_ads(context)["placements"].get(slot)}
