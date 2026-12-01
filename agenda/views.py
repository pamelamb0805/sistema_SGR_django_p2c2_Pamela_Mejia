"""
Vistas de agenda. Plantillas (templates/agenda/):
  compromiso_.html  modo: lista | form | detalle | resumen
  historial.html    línea de tiempo de transiciones de un compromiso

Permisos: la agenda es colectiva, por lo que todo el equipo de una delegación la consulta;
registrar -> Funcionario y Delegado; cambiar estado/editar -> el responsable o la supervisión;
reasignar -> Delegado (su delegación), Coordinador y Administrador.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from activities.services import actividades_visibles
from core.exceptions import ReglaNegocioError
from core.mixins import (
    ROLES_OPERATIVOS,
    AccionPostView,
    GuardarMixin,
    ModoMixin,
    RolRequeridoMixin,
    es_transversal,
    tiene_permiso,
    tiene_rol,
    denegar_acceso,
)
from measurement.models import Periodo
from organizations.models import Delegacion, Funcionario

from .forms import CompromisoForm, EstadoForm, ReasignarForm
from .models import Compromiso
from .services import (
    CRUDCompromiso, CRUDHistorialTransiciones, supervisa, compromisos_visibles, puede_gestionar,
)

from django.http import HttpResponse
from openpyxl import Workbook
from django.core.paginator import Paginator
from core.pagination import PageSizeMixin, PAGE_SIZE_OPTIONS, get_page_size
from core.reporting import incorporar_metadatos_informe
from core.reporting import informe_excel
from core.decorators import permiso_requerido
from django.db.models import Q
from core.busquedas import busqueda_general
from core.busquedas import consulta_busqueda_general
from core.exportacion_pdf import exportar_excel_a_pdf

@login_required
def redirigir_resumen(request):
    """Compatibilidad con enlaces antiguos del resumen de agenda."""

    query = request.GET.urlencode()

    url = reverse("agenda:compromiso_list")

    if query:
        url = f"{url}?{query}"

    return redirect(url)


def _filtrar(qs, g):
    """Aplica filtros específicos y búsqueda general sobre los datos del compromiso."""

    for campo, filtro in (
        ("funcionario", "funcionario_id"),
        ("estado", "estado"),
        ("periodo", "periodo_id"),
        ("delegacion", "delegacion_id"),
        ("fecha_desde", "fecha_comprometida__gte"),
        ("fecha_hasta", "fecha_comprometida__lte"),
    ):
        valor = g.get(campo, "").strip()
        if valor:
            qs = qs.filter(**{filtro: valor})

    territorio = g.get("territorio", "").strip()
    if territorio:
        qs = qs.filter(territorio__icontains=territorio)

    termino = g.get("q", "").strip()

    
    if termino:
        consulta = (
            Q(solicitante__icontains=termino)
            | Q(origen__icontains=termino)
            | Q(territorio__icontains=termino)
            | Q(observacion__icontains=termino)
            | Q(area_apoyo__icontains=termino)
            | Q(estado__icontains=termino)
            | Q(funcionario__nombre__icontains=termino)
            | Q(delegacion__nombre__icontains=termino)
            | Q(item_medible__nombre_item__icontains=termino)
        )

        # Buscar también por el número del compromiso.
        identificador = termino.lstrip("#").strip()

        if identificador.isdigit():
            consulta |= Q(id_compromiso=int(identificador))
        
        consulta |= consulta_busqueda_general(qs, termino)
        qs = qs.filter(consulta).distinct()

        qs = qs.filter(consulta).distinct()

    plazo = g.get("plazo", "")

    if plazo == "vencido":
        qs = qs.vencidos()
    elif plazo == "por_vencer":
        qs = qs.por_vencer()
    elif plazo == "abiertos":
        qs = qs.abiertos()

    return qs

class OperativoMixin(RolRequeridoMixin):
    roles_permitidos = ROLES_OPERATIVOS



class CompromisoListView(PageSizeMixin, RolRequeridoMixin, ModoMixin, ListView):
    """Agenda colectiva con indicadores y resumen de cumplimiento."""

    permisos_permitidos = ("agenda.ver",)
    template_name = "agenda/compromiso_.html"
    context_object_name = "compromisos"
    paginate_by = 20
    page_size_session_key = "compromiso_page_size"
    titulo = "Agenda colectiva"
    roles_edicion = ROLES_OPERATIVOS

    def get_queryset(self):
        qs = compromisos_visibles(
            self.request.user
        ).prefetch_related("historial")

        return _filtrar(qs, self.request.GET).select_related(
            "funcionario",
            "delegacion",
            "periodo",
            "item_medible",
        ).order_by(
            "fecha_comprometida",
            "id_compromiso",
        )

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        g = self.request.GET
        usuario = self.request.user

        # Conjunto completo filtrado, sin limitarlo a la página actual.
        queryset_filtrado = self.object_list

        # Indicadores generales de la agenda.
        resumen = CRUDCompromiso.resumen_colectivo(
            queryset_filtrado
        )

        plazos = CRUDCompromiso.controlar_plazos(
            queryset=queryset_filtrado
        )

        visibles = compromisos_visibles(usuario)

        contexto.update(
            filtros=g,
            estados=Compromiso.ESTADOS,
            periodos=Periodo.objects.all(),

            funcionarios=Funcionario.objects.filter(
                pk__in=visibles.values("funcionario_id")
            ),

            delegaciones=(
                Delegacion.objects.all()
                if es_transversal(usuario)
                else []
            ),

            resumen=resumen,
            plazos=plazos,
            hoy=timezone.localdate(),

            page_size=get_page_size(
                self.request,
                self.page_size_session_key,
            ),
            page_size_options=PAGE_SIZE_OPTIONS,
        )

        return contexto


class CompromisoDetailView(RolRequeridoMixin, ModoMixin, DetailView):
    permisos_permitidos = ('agenda.ver',)
    template_name = "agenda/compromiso_.html"
    context_object_name = "compromiso"
    modo = "detalle"

    def get_queryset(self):
        return compromisos_visibles(self.request.user).prefetch_related("historial")

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        c, user = self.object, self.request.user
        gestiona = puede_gestionar(user, c)
        es_supervisor = supervisa(user, c.delegacion_id)
        puede_cambiar = gestiona and (not c.realizado or es_supervisor)
        contexto.update(
            titulo=f"Compromiso {c.pk}", puede_gestionar=gestiona, puedesupervisar=supervisa,
            puede_editar=gestiona and not c.realizado,
            estado_form=EstadoForm(compromiso=c) if puede_cambiar else None,
            reasignar_form=ReasignarForm(usuario=user, compromiso=c) if es_supervisor and not c.realizado else None,
            historial=CRUDHistorialTransiciones.mostrar_historial_por_compromiso(c.pk),
        )
        return contexto


class _FormularioCompromisoMixin(ModoMixin, GuardarMixin):
    model = Compromiso
    form_class = CompromisoForm
    template_name = "agenda/compromiso_.html"
    modo = "form"
    roles_edicion = ROLES_OPERATIVOS

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["usuario"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto["origenes"] = CompromisoForm.ORIGENES
        return contexto

    def get_success_url(self):
        return reverse("agenda:compromiso_detail", args=[self.object.pk])


class CompromisoCreateView(OperativoMixin, _FormularioCompromisoMixin, CreateView):
    permisos_permitidos = ('agenda.registrar',)
    titulo = "Nuevo compromiso"
    mensaje_exito = "Compromiso registrado en la agenda colectiva."

    def get_initial(self):
        """Si viene desde una actividad (?actividad=<id>) se precargan origen y solicitante."""
        inicial = super().get_initial()
        pk = self.request.GET.get("actividad")
        if pk and pk.isdigit():
            actividad = actividades_visibles(self.request.user).filter(pk=pk).first()
            if actividad:
                self.actividad_origen = actividad
                inicial.update(origen=f"Actividad {actividad.codigo}", solicitante=actividad.contacto)
        return inicial

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto["actividad_origen"] = getattr(self, "actividad_origen", None)
        return contexto

    def guardar(self, form):
        self.object = CRUDCompromiso.crear_compromiso(form.instance, self.request.user)


class CompromisoUpdateView(OperativoMixin, _FormularioCompromisoMixin, UpdateView):
    permisos_permitidos = ('agenda.editar',)
    titulo = "Editar compromiso"
    mensaje_exito = "Compromiso actualizado."

    def get_queryset(self):
        return compromisos_visibles(self.request.user)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.realizado or not puede_gestionar(request.user, self.object):
            messages.error(request, "Este compromiso no puede editarse (está realizado o no es de su responsabilidad).")
            return redirect("agenda:compromiso_detail", pk=self.object.pk)
        return super().get(request, *args, **kwargs)

    def guardar(self, form):
        self.object = CRUDCompromiso.modificar_compromiso(form.instance, self.request.user)


class CompromisoEstadoView(AccionPostView):
    permisos_permitidos = ('agenda.estado',)
    roles_permitidos = ()      # la autorización fina se valida en el servicio

    def get_objeto(self, pk):
        return get_object_or_404(compromisos_visibles(self.request.user), pk=pk)

    def accion(self, request, objeto):
        form = EstadoForm(request.POST, compromiso=objeto)
        if not form.is_valid():
            raise ReglaNegocioError("Seleccione un estado permitido para este compromiso.")
        CRUDCompromiso.actualizar_estado(objeto, form.cleaned_data["estado"],
                                         form.cleaned_data["observacion"], request.user)
        return f"Estado actualizado a «{form.cleaned_data['estado']}»."

    def get_redirect(self, objeto):
        return reverse("agenda:compromiso_detail", args=[objeto.pk])


class CompromisoReasignarView(AccionPostView):
    permisos_permitidos = ('agenda.reasignar',)
    roles_permitidos = ()

    def get_objeto(self, pk):
        return get_object_or_404(compromisos_visibles(self.request.user), pk=pk)

    def accion(self, request, objeto):
        form = ReasignarForm(request.POST, usuario=request.user, compromiso=objeto)
        if not form.is_valid():
            raise ReglaNegocioError("Seleccione al nuevo responsable e indique el motivo.")
        CRUDCompromiso.reasignar_responsable(objeto, form.cleaned_data["funcionario"],
                                             form.cleaned_data["motivo"], request.user)
        return f"Compromiso reasignado a {form.cleaned_data['funcionario'].nombre}."

    def get_redirect(self, objeto):
        return reverse("agenda:compromiso_detail", args=[objeto.pk])


class CompromisoHistorialView(RolRequeridoMixin, DetailView):
    permisos_permitidos = ('agenda.ver',)
    template_name = "agenda/historial.html"
    context_object_name = "compromiso"

    def get_queryset(self):
        return compromisos_visibles(self.request.user)

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto.update(titulo=f"Historial del compromiso {self.object.pk}",
                        historial=CRUDHistorialTransiciones.mostrar_historial_por_compromiso(self.object.pk))
        return contexto




@login_required
def resumen_colectivo(request):
    """Resumen colectivo y control de plazos."""

    autorizado = (
        tiene_rol(request.user, "Administrador")
        or tiene_permiso(request.user, "agenda.ver")
    )

    if not autorizado:
        return denegar_acceso(
            request,
            "Su rol no tiene autorización para consultar el resumen de agenda.",
        )

    g = request.GET
    visibles = compromisos_visibles(request.user)

    periodo = None

    if g.get("periodo", "").isdigit():
        periodo = Periodo.objects.filter(
            pk=g["periodo"]
        ).first()
    elif "periodo" not in g:
        periodo = Periodo.objects.vigente()

    filtros = g.copy()

    if periodo:
        filtros["periodo"] = str(periodo.pk)

    qs = _filtrar(
        visibles.prefetch_related("historial"),
        filtros,
    )

    resumen = CRUDCompromiso.resumen_colectivo(qs)

    page_size = get_page_size(
        request,
        "agenda_resumen_page_size",
    )

    paginator = Paginator(
        resumen["filas"],
        page_size,
    )

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    resumen["filas"] = page_obj.object_list

    compromisos_detalle = qs.select_related(
        "funcionario",
        "delegacion",
        "periodo",
        "solicitud_vecinal",
        "item_medible",
    ).order_by(
        "fecha_comprometida",
        "id_compromiso",
    )

    return render(
        request,
        "agenda/compromiso_.html",
        {
            "modo": "resumen",
            "titulo": "Resumen de la agenda colectiva",
            "periodo": periodo,
            "filtros": g,
            "periodos": Periodo.objects.all(),
            "delegaciones": (
                Delegacion.objects.all()
                if es_transversal(request.user)
                else []
            ),
            "resumen": resumen,
            "compromisos_detalle": compromisos_detalle,
            "plazos": CRUDCompromiso.controlar_plazos(
                queryset=qs
            ),
            "hoy": timezone.localdate(),
            "page_obj": page_obj,
            "page_size": page_size,
            "page_size_options": PAGE_SIZE_OPTIONS,
        },
    )

@permiso_requerido("agenda.exportar")
@informe_excel("Informe de compromisos")
def exportar_compromisos_excel(request):
    queryset = compromisos_visibles(request.user).prefetch_related(
        "historial"
    )
    queryset = _filtrar(queryset, request.GET)

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Compromisos"

    hoja.append([
        "Identificador",
        "Fecha comprometida",
        "Solicitante",
        "Origen",
        "Territorio",
        "Responsable",
        "Delegación",
        "Ítem medible",
        "Período",
        "Área de apoyo",
        "Estado",
        "Plazo",
        "Observación",
    ])

    for compromiso in queryset.order_by(
        "fecha_comprometida", "id_compromiso"
    ):
        hoja.append([
            compromiso.pk,
            compromiso.fecha_comprometida.strftime("%d/%m/%Y"),
            compromiso.solicitante,
            compromiso.origen,
            compromiso.territorio,
            compromiso.funcionario.nombre,
            compromiso.delegacion.nombre,
            (
                compromiso.item_medible.nombre_item
                if compromiso.item_medible else ""
            ),
            str(compromiso.periodo or ""),
            compromiso.area_apoyo,
            compromiso.estado,
            compromiso.plazo,
            compromiso.observacion,
        ])

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        'attachment; filename="compromisos_filtrados.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"

    libro.save(respuesta)
    return respuesta


@permiso_requerido("agenda.exportar")
@informe_excel("Resumen de agenda colectiva")
def exportar_resumen_colectivo_excel(request):
    """Exporta el resumen colectivo completo con los filtros aplicados."""

    g = request.GET
    visibles = compromisos_visibles(request.user)

    periodo = None

    if g.get("periodo", "").isdigit():
        periodo = Periodo.objects.filter(
            pk=g["periodo"]
        ).first()
    elif "periodo" not in g:
        periodo = Periodo.objects.vigente()

    filtros = g.copy()

    if periodo:
        filtros["periodo"] = str(periodo.pk)

    queryset = _filtrar(
        visibles.prefetch_related("historial"),
        filtros,
    )

    resumen = CRUDCompromiso.resumen_colectivo(queryset)

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Resumen agenda"

    hoja.append(["Resumen de agenda colectiva"])
    hoja.append([
        "Generado",
        timezone.localtime().strftime("%d/%m/%Y %H:%M"),
    ])
    hoja.append([
        "Período",
        str(periodo) if periodo else "Todos",
    ])
    hoja.append([])

    estados = resumen["estados"]

    hoja.append(
        ["Funcionario"]
        + estados
        + [
            "Total",
            "Realizados",
            "% realizado",
            "% pendiente",
        ]
    )

    for fila in resumen["filas"]:
        hoja.append(
            [fila["nombre"]]
            + [
                fila["por_estado"].get(estado, 0)
                for estado in estados
            ]
            + [
                fila["total"],
                fila["realizados"],
                float(fila["pct_realizado"]),
                float(fila["pct_pendiente"]),
            ]
        )

    total = resumen["total"]

    hoja.append(
        ["TOTAL"]
        + [
            total["por_estado"].get(estado, 0)
            for estado in estados
        ]
        + [
            total["total"],
            total["realizados"],
            float(total["pct_realizado"]),
            float(total["pct_pendiente"]),
        ]
    )

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        'attachment; filename="resumen_agenda.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"

    libro.save(respuesta)
    return respuesta

# Exportaciones PDF institucionales.
def exportar_compromisos_pdf(request):
    return exportar_excel_a_pdf(
        request, exportar_compromisos_excel,
        "Informe de compromisos", "compromisos.pdf",
    )


def exportar_resumen_colectivo_pdf(request):
    return exportar_excel_a_pdf(
        request, exportar_resumen_colectivo_excel,
        "Resumen de agenda colectiva", "resumen_agenda.pdf",
    )
