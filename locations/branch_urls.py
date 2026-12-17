from django.urls import path
from assets import catalog
from . import branch_views as views

app_name = 'branches'
urlpatterns = [
    path('', views.branch_list, name='list'),
    path('nowa/', views.branch_create, name='create'),
    path('<int:branch_id>/edytuj/', views.branch_edit, name='edit'),
    path('<int:branch_id>/kartoteka/', catalog.catalog_view, name='catalog'),
    path('<int:branch_id>/api/', catalog.catalog_api, name='catalog-api'),
    path('<int:branch_id>/eksport/', catalog.catalog_export, name='catalog-export'),
    path('<int:branch_id>/lokalizacje/', views.branch_detail, {'section': 'locations'}, name='locations'),
    path('<int:branch_id>/informacje/', views.branch_detail, {'section': 'info'}, name='info'),
]
