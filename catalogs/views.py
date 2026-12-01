"""
Vistas de catalogs. Plantilla única: templates/catalogs/catalogo_.html (variable `modo`).
- Lectura del listado: Administrador, Coordinador y Delegado.
- Escritura: solo Administrador (HU-27).
- API por área: cualquier usuario autenticado (alimenta los formularios de registro).
"""
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse, HttpResponse
from openpyxl import Workbook
from django.shortcuts import get_object_or_404
from django.views.generic import CreateView, DetailView, ListView, UpdateView
from core.mixins import (
    ROLES_CONFIGURACION, ROLES_SUPERVISION, AccionPostView, GuardarMixin, ModoMixin, RolRequeridoMixin,
)

from .forms import CatalogoForm
from .models import Catalogo, CatalogoVersion
from .services import CRUDCatalogo
from core.mixins import ModalFormPageMixin
from core.pagination import PageSizeMixin   
from core.decorators import permiso_requerido
from core.exportacion_pdf import exportar_excel_a_pdf
from core.busquedas import consulta_busqueda_general

class LecturaMixin(RolRequeridoMixin):
    roles_permitidos = ROLES_SUPERVISION


class EscrituraMixin(RolRequeridoMixin):
    roles_permitidos = ROLES_CONFIGURACION


def _areas():
    return list(Catalogo.objects.order_by("area").values_list("area", flat=True).distinct())


class CatalogoListView(PageSizeMixin, LecturaMixin, ModoMixin, ListView):
    permisos_permitidos = ('catalogos.ver',)
    model = Catalogo
    template_name = "catalogs/catalogo_.html"
    context_object_name = "elementos"
    paginate_by = 15
    page_size_session_key = "catalogo_page_size"
    titulo = "Catálogos de actividades y servicios"

    def get_queryset(self):
        qs = super().get_queryset()
        g = self.request.GET

        if g.get("q", "").strip():
            term = g["q"].strip()

            consulta = (
                Q(nombre__icontains=term)
                | Q(codigo__icontains=term)
                | Q(descripcion__icontains=term)
            )

            consulta |= consulta_busqueda_general(qs, term)
            qs = qs.filter(consulta).distinct()

        for campo in ("tipo_catalogo", "area", "estado"):
            if g.get(campo):
                qs = qs.filter(**{campo: g[campo]})

        return qs

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        g = self.request.GET

        contexto.update(
            total_resultados=self.get_queryset().count(),
            q=g.get("q", ""),
            tipo_sel=g.get("tipo_catalogo", ""),
            area_sel=g.get("area", ""),
            estado_sel=g.get("estado", ""),
            tipos=Catalogo.TIPOS,
            estados=Catalogo.ESTADOS,
            areas=_areas(),
        )

        return contexto

class CatalogoFormMixin(EscrituraMixin, ModalFormPageMixin, ModoMixin, GuardarMixin):
    model = Catalogo
    form_class = CatalogoForm
    template_name = "catalogs/catalogo_.html"
    modo = "form"
    success_url_name = "catalogs:catalogo_list"
    list_view_class = CatalogoListView

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto["areas"] = _areas()
        return contexto


class CatalogoCreateView(CatalogoFormMixin, CreateView):
    permisos_permitidos = ('catalogos.editar',)
    titulo = "Nuevo elemento de catálogo"
    mensaje_exito = "Elemento creado."

    def guardar(self, form):
        self.object = CRUDCatalogo.crear_elemento_catalogo(form.instance, self.request.user)


class CatalogoUpdateView(CatalogoFormMixin, UpdateView):
    permisos_permitidos = ('catalogos.editar',)
    titulo = "Editar elemento de catálogo"
    mensaje_exito = "Elemento actualizado. Los registros históricos no se alteran."

    def guardar(self, form):
        self.object = CRUDCatalogo.modificar_elemento_catalogo(form.instance, self.request.user)


class CatalogoToggleView(AccionPostView):
    permisos_permitidos = ('catalogos.editar',)
    redirect_name = "catalogs:catalogo_list"

    def get_objeto(self, pk):
        return get_object_or_404(Catalogo, pk=pk)

    def accion(self, request, objeto):
        if objeto.activo:
            CRUDCatalogo.desactivar_elemento_catalogo(objeto, request.user)
            return f"«{objeto.nombre}» desactivado: no se ofrecerá en registros nuevos."
        CRUDCatalogo.activar_elemento_catalogo(objeto, request.user)
        return f"«{objeto.nombre}» activado."
class CatalogoHistorialView(LecturaMixin, DetailView):
    permisos_permitidos = ('catalogos.ver',)
    model = Catalogo
    template_name = "catalogs/catalogo_historial.html"
    context_object_name = "elemento"

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        versiones = (
            CatalogoVersion.objects
            .filter(objeto_id=self.object.pk)
            .select_related("creado_por")
            .order_by("-numero_version")
        )

        contexto["versiones"] = versiones
        contexto["total_versiones"] = versiones.count()
        contexto["titulo"] = (
            f"Historial del catálogo: {self.object.nombre}"
        )

        return contexto
    
@login_required
@permiso_requerido(
    "catalogos.ver",
    respuesta_json=True,
)
def catalogo_por_area(request):
    """Devuelve los elementos activos del catálogo para el área indicada."""

    elementos = CRUDCatalogo.mostrar_catalogo_por_area(
        request.GET.get("area") or None,
        request.GET.get("tipo") or None,
    )

    return JsonResponse({
        "resultados": [
            {
                "id": elemento.pk,
                "nombre": elemento.nombre,
                "tipo": elemento.tipo_catalogo,
                "area": elemento.area,
            }
            for elemento in elementos
        ]
    })

@permiso_requerido("catalogos.ver")
def exportar_catalogos_excel(request):
    """Exporta los catálogos que coinciden con los filtros recibidos."""

    queryset = Catalogo.objects.all()
    filtros = request.GET

    termino = filtros.get("q", "").strip()

    if termino:
        consulta = (
            Q(nombre__icontains=termino)
            | Q(codigo__icontains=termino)
            | Q(descripcion__icontains=termino)
        )

        consulta |= consulta_busqueda_general(queryset, termino)
        queryset = queryset.filter(consulta).distinct()

    for campo in (
        "tipo_catalogo",
        "area",
        "estado",
    ):
        valor = filtros.get(campo, "").strip()

        if valor:
            queryset = queryset.filter(**{campo: valor})

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Catalogos"

    hoja.append([
        "Código",
        "Tipo",
        "Nombre",
        "Descripción",
        "Tipo de atención padre",
        "Área",
        "Estado",
    ])

    for item in queryset.select_related("tipo_atencion_padre"):
        hoja.append([
            item.codigo,
            item.tipo_catalogo,
            item.nombre,
            item.descripcion,
            (
                item.tipo_atencion_padre.nombre
                if item.tipo_atencion_padre_id
                else ""
            ),
            item.area,
            item.estado,
        ])

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )

    respuesta["Content-Disposition"] = (
        'attachment; filename="catalogos_filtrados.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"

    libro.save(respuesta)

    return respuesta


def exportar_catalogos_pdf(request):
    return exportar_excel_a_pdf(request, exportar_catalogos_excel, "Informe de catálogos", "catalogos.pdf")
