from django.urls import path

from . import views

app_name = "geo"

urlpatterns = [
    path("", views.MapView.as_view(), name="map"),
    path("cuaca/", views.WeatherView.as_view(), name="weather"),
    path("cuaca/riwayat/", views.WeatherHistoryView.as_view(), name="weather_history"),
    path("cari/", views.PlaceSearchView.as_view(), name="search"),
    path("poligon/", views.PolygonCreateView.as_view(), name="polygon_create"),
    path("poligon/<int:pk>/", views.PolygonDetailView.as_view(), name="polygon_detail"),
    path("poligon/<int:pk>/data/", views.PolygonDataView.as_view(), name="polygon_data"),
    path("poligon/<int:pk>/data.csv", views.PolygonCsvView.as_view(), name="polygon_csv"),
    path("poligon/<int:pk>/ndvi.png", views.NdviImageView.as_view(), name="polygon_ndvi"),
    path("poligon/<int:pk>/ndvi.json", views.NdviDataView.as_view(), name="polygon_ndvi_data"),
]
