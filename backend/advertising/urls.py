from django.urls import path

from .views import ads_txt

app_name = "advertising"
urlpatterns = [path("ads.txt", ads_txt, name="ads_txt")]
