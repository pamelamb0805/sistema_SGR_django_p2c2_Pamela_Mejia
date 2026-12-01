from django.urls import path

from . import views

app_name = "social"

urlpatterns = [
    # Casos
    path("", views.CasoListView.as_view(), name="caso_list"),
    path("nuevo/", views.CasoCreateView.as_view(), name="caso_create"),
    path("estadisticas/", views.estadisticas, name="estadisticas"),


    path(
        "estadisticas/exportar-excel/",
        views.exportar_estadisticas_excel,
        name="estadisticas_exportar_excel",
    ),


    path(
    "exportar-excel/",
    views.exportar_casos_excel,
    name="caso_exportar_excel",
    ),

    # Selector dependiente
    path(
        "ajax/subatenciones/",
        views.cargar_subatenciones,
        name="cargar_subatenciones",
    ),

    # Detalle y edición de casos
    path("<int:pk>/", views.CasoDetailView.as_view(), name="caso_detail"),
    path("<int:pk>/editar/", views.CasoUpdateView.as_view(), name="caso_update"),
    path("<int:pk>/estado/", views.CasoEstadoView.as_view(), name="caso_estado"),

    # Gestiones
    path(
        "<int:pk>/gestiones/nueva/",
        views.GestionCreateView.as_view(),
        name="gestion_create",
    ),
    path(
        "gestiones/<int:pk>/editar/",
        views.GestionUpdateView.as_view(),
        name="gestion_update",
    ),
    path("exportar-pdf/", views.exportar_casos_pdf, name="caso_exportar_pdf"),
    path("estadisticas/exportar-pdf/", views.exportar_estadisticas_pdf, name="estadisticas_exportar_pdf"),
]
