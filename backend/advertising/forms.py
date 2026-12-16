from django import forms
from django.contrib.admin.widgets import AdminTextareaWidget

from .models import AdPlacement, AdSenseConfiguration


class AdSenseConfigurationForm(forms.ModelForm):
    class Meta:
        model = AdSenseConfiguration
        fields = ["enabled", "site_code"]
        widgets = {"site_code": AdminTextareaWidget(attrs={"rows": 7, "spellcheck": "false"})}


class AdPlacementForm(forms.ModelForm):
    class Meta:
        model = AdPlacement
        fields = ["name", "enabled", "show_desktop", "show_mobile", "code"]
        widgets = {"code": AdminTextareaWidget(attrs={"rows": 12, "spellcheck": "false"})}
