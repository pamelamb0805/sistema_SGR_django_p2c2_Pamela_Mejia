"""
Servicios de agenda (equivalen a CRUDCompromiso y CRUDHistorialTransiciones del diagrama de clases).

Flujo del PDF (4.2): registrar compromiso -> definir solicitante, territorio, responsable, fecha
y área de apoyo -> actualizar estado -> registrar observaciones -> consolidar porcentajes.

Un compromiso "Realizado" asociado a un ítem medible alimenta el indicador individual una sola vez
(measurement.CalculoIndicadores.recalcular_para se llama al entrar o salir de ese estado).
"""
import json
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.exceptions import ReglaNegocioError
from core.mixins import (
    ROLES_SUPERVISION,
    auditar,
    es_transversal,
    get_funcionario,
    tiene_rol,
    tiene_permiso,
    filtrar_por_ambito,
)
from core.services import (
    guardar,
    snapshot,
    _notificar_crud,
)
from measurement.models import Periodo
from measurement.services import CalculoIndicadores
from organizations.models import Funcionario

from .models import Compromiso, HistorialTransiciones

def _exigir_permiso(actor, permiso, mensaje=None):
    if not tiene_permiso(actor, permiso):
        raise ReglaNegocioError(
            mensaje or "No tiene permiso para realizar esta operación."
        )
    
# ---------------------------------------------------------------------------
# Visibilidad y permisos (CA-07)
# ---------------------------------------------------------------------------
def _exigir_permiso(actor, permiso, mensaje):
    """Valida permisos funcionales en la capa de servicios."""
    if not tiene_permiso(actor, permiso):
        raise ReglaNegocioError(mensaje)

def compromisos_visibles(user):
    """
    Agenda colectiva:
    muestra compromisos normales y compromisos vinculados
    a solicitudes vecinales, respetando el ámbito autorizado.
    """
    qs = Compromiso.objects.select_related(
        "funcionario",
        "delegacion",
        "item_medible",
        "periodo",
    )

    return filtrar_por_ambito(
        qs,
        user,
        "delegacion_id",
    )

def _es_responsable(actor, compromiso):
    f = get_funcionario(actor)
    return f is not None and f.pk == compromiso.funcionario_id



def supervisa(actor, delegacion_id):
    """
    Comprueba si el actor tiene un rol de supervisión y autorización
    sobre la delegación indicada.
    """
    if not getattr(actor, "is_authenticated", False):
        return False

    if getattr(actor, "is_superuser", False):
        return True

    if not tiene_rol(actor, *ROLES_SUPERVISION):
        return False

    if delegacion_id is None:
        return False

    return filtrar_por_ambito(
        Funcionario.objects.filter(delegacion_id=delegacion_id),
        actor,
        "delegacion_id",
    ).exists()

def puede_gestionar(actor, compromiso):
    return _es_responsable(actor, compromiso) or supervisa(actor, compromiso.delegacion_id)



def funcionarios_asignables(actor):
    """
    Devuelve únicamente funcionarios activos que el actor puede asignar.
    La supervisión respeta los alcances propia, multiples y global.
    """
    activos = Funcionario.objects.filter(
        estado=Funcionario.ESTADO_ACTIVO
    ).select_related("cargo", "delegacion")

    if not getattr(actor, "is_authenticated", False):
        return activos.none()

    if getattr(actor, "is_superuser", False):
        return activos

    funcionario = get_funcionario(actor)
    if funcionario is None or not funcionario.activo:
        return activos.none()

    if tiene_rol(actor, *ROLES_SUPERVISION):
        return filtrar_por_ambito(activos, actor, "delegacion_id")

    return activos.filter(pk=funcionario.pk)


def _validar_item(compromiso):
    item = compromiso.item_medible
    if item is not None and item.cargo_id != compromiso.funcionario.cargo_id:
        raise ReglaNegocioError("El ítem medible no corresponde al cargo del responsable.")


def _periodo_cerrado_con_item(compromiso):
    """Un compromiso con ítem en un período cerrado no puede alterar resultados (RN-013)."""
    if compromiso.item_medible_id and compromiso.periodo_id:
        return not Periodo.objects.get(pk=compromiso.periodo_id).abierto
    return False


def _validar_item_solicitud_para_realizar(compromiso):
    """
    RF-020:
    Una solicitud vecinal solo puede cerrarse como realizada
    si su compromiso está asociado a un ítem que contabiliza
    compromisos y existe una meta para el funcionario y período.

    Evita concluir solicitudes que nunca podrían reflejarse
    en los indicadores individuales y de delegación.
    """
    if not compromiso.solicitud_vecinal_id:
        return

    if not compromiso.item_medible_id:
        raise ReglaNegocioError(
            "No se puede marcar como Realizada esta solicitud vecinal. "
            "Primero debe asignar un ítem medible desde el detalle "
            "de la solicitud."
        )

    item = compromiso.item_medible

    if not item.contabiliza_compromisos:
        raise ReglaNegocioError(
            "El ítem medible seleccionado no contabiliza compromisos. "
            "Seleccione un ítem configurado para aportar al avance."
        )

    if item.cargo_id != compromiso.funcionario.cargo_id:
        raise ReglaNegocioError(
            "El ítem medible no corresponde al cargo del funcionario responsable."
        )

    if not compromiso.periodo_id:
        raise ReglaNegocioError(
            "El compromiso no tiene un período de medición asociado."
        )

    from measurement.models import Meta

    existe_meta = Meta.objects.filter(
        funcionario_id=compromiso.funcionario_id,
        item_id=compromiso.item_medible_id,
        periodo_id=compromiso.periodo_id,
        cargo_id=compromiso.funcionario.cargo_id,
    ).exists()

    if not existe_meta:
        raise ReglaNegocioError(
            "El funcionario no tiene una meta configurada para este ítem "
            "en el período del compromiso. Configure la meta antes "
            "de cerrar la solicitud."
        )


def _recalcular(compromiso):
    if compromiso.item_medible_id and compromiso.periodo_id:
        CalculoIndicadores.recalcular_para(compromiso.funcionario_id, compromiso.item_medible_id,
                                           compromiso.periodo_id)


# ---------------------------------------------------------------------------
# CRUDHistorialTransiciones (RF-018)
# ---------------------------------------------------------------------------
class CRUDHistorialTransiciones:
    @staticmethod
    def registrar_cambio_estado(compromiso, estado_anterior, estado_nuevo, observacion="", funcionario=None):
        return HistorialTransiciones.objects.create(
            compromiso=compromiso, estado_anterior=estado_anterior, estado_nuevo=estado_nuevo,
            observacion=(observacion or "").strip(), funcionario=funcionario)

    @staticmethod
    def mostrar_historial_por_compromiso(id_compromiso):
        return HistorialTransiciones.objects.filter(compromiso_id=id_compromiso).select_related("funcionario")


# ---------------------------------------------------------------------------
# CRUDCompromiso (RF-016 a RF-021, HU-02, HU-12 a HU-15)
# ---------------------------------------------------------------------------
class CRUDCompromiso:
    @staticmethod
    def crear_compromiso(compromiso, actor=None):
        _exigir_permiso(
            actor,
            "agenda.registrar",
            "No tiene permiso para registrar compromisos.",
        )

        creador = get_funcionario(actor)
        if creador is None:
            raise ReglaNegocioError(
                "Su usuario no tiene un funcionario asociado."
            )

        responsable = compromiso.funcionario

        if not funcionarios_asignables(actor).filter(
            pk=responsable.pk
        ).exists():
            raise ReglaNegocioError(
                "No puede asignar compromisos a ese funcionario."
            )

        if compromiso.fecha_comprometida < timezone.localdate():
            raise ReglaNegocioError(
                "La fecha comprometida no puede estar en el pasado."
            )

        _validar_item(compromiso)

        with transaction.atomic():
            compromiso.estado = Compromiso.ESTADO_INGRESADO
            compromiso.delegacion_id = responsable.delegacion_id
            compromiso.periodo = Periodo.objects.para_fecha(
                compromiso.fecha_comprometida
            )

            guardar(compromiso, actor, "compromiso")

            CRUDHistorialTransiciones.registrar_cambio_estado(
                compromiso,
                "",
                Compromiso.ESTADO_INGRESADO,
                "Compromiso registrado.",
                creador,
            )

        return compromiso
    @staticmethod
    def mostrar_compromisos_por_delegacion(delegacion):
        return Compromiso.objects.filter(delegacion=delegacion).select_related("funcionario", "item_medible")

    @staticmethod
    def modificar_compromiso(compromiso, actor=None):
        _exigir_permiso(
            actor,
            "agenda.editar",
            "No tiene permiso para editar compromisos.",
        )

        original = Compromiso.objects.get(pk=compromiso.pk)

        if not puede_gestionar(actor, original):
            raise ReglaNegocioError(
                "No tiene autorización sobre este compromiso."
            )

        if original.realizado:
            raise ReglaNegocioError(
                "Un compromiso realizado no puede modificarse."
            )

        if compromiso.funcionario_id != original.funcionario_id:
            raise ReglaNegocioError(
                "Para cambiar el responsable use la opción «Reasignar»."
            )

        _validar_item(compromiso)

        cambia_fecha = (
            compromiso.fecha_comprometida
            != original.fecha_comprometida
        )

        if cambia_fecha:
            if compromiso.fecha_comprometida < timezone.localdate():
                raise ReglaNegocioError(
                    "La nueva fecha comprometida no puede estar en el pasado."
                )

            if (
                not (compromiso.observacion or "").strip()
                or compromiso.observacion == original.observacion
            ):
                raise ReglaNegocioError(
                    "Indique en la observación el motivo del cambio de fecha."
                )

        with transaction.atomic():
            compromiso.periodo = Periodo.objects.para_fecha(
                compromiso.fecha_comprometida
            )

            guardar(compromiso, actor, "compromiso")

            if cambia_fecha:
                CRUDHistorialTransiciones.registrar_cambio_estado(
                    compromiso,
                    original.estado,
                    original.estado,
                    (
                        f"Fecha reprogramada del "
                        f"{original.fecha_comprometida:%d/%m/%Y} al "
                        f"{compromiso.fecha_comprometida:%d/%m/%Y}. "
                        f"{compromiso.observacion}"
                    ).strip(),
                    get_funcionario(actor),
                )

        return compromiso
    

    @staticmethod
    def actualizar_estado(
        compromiso,
        nuevo_estado,
        observacion="",
        actor=None,
        sincronizar_solicitud=True,
    ):
        """
        Actualiza el estado del compromiso.

        RF-018:
        Registra cada transición con autor, fecha y observación.

        RF-020:
        Al entrar en Realizado, recalcula el indicador una sola vez.
        Al reabrir, recalcula y descuenta el aporte del compromiso.

        Solicitudes vecinales:
        No permite concluir una solicitud sin ítem medible y meta
        configurados para su responsable y período.
        """
        _exigir_permiso(
            actor,
            "agenda.estado",
            "No tiene permiso para cambiar estados de compromisos.",
        )

        observacion = (observacion or "").strip()
        autor = get_funcionario(actor)

        if autor is None:
            raise ReglaNegocioError(
                "No se pudo identificar al funcionario que realiza el cambio."
            )

        with
        transaction.atomic():
            c = (
                Compromiso.objects
                .select_for_update()
                .select_related(
                    "funcionario",
                    "funcionario__cargo",
                    "delegacion",
                    "item_medible",
                    "periodo",
                )
                .get(pk=compromiso.pk)
            )

            if not puede_gestionar(actor, c):
                raise ReglaNegocioError(
                    "No tiene permiso para cambiar el estado "
                    "de este compromiso."
                )

            anterior = c.estado

            if nuevo_estado == anterior:
                raise ReglaNegocioError(
                    f"El compromiso ya está en estado «{anterior}»."
                )

            if nuevo_estado not in Compromiso.TRANSICIONES.get(
                anterior,
                (),
            ):
                raise ReglaNegocioError(
                    f"Transición no permitida: de «{anterior}» "
                    f"a «{nuevo_estado}»."
                )

            if (
                nuevo_estado == Compromiso.ESTADO_PENDIENTE
                and not observacion
            ):
                raise ReglaNegocioError(
                    "Indique en la observación por qué queda pendiente."
                )

            if anterior == Compromiso.ESTADO_REALIZADO:
                if not supervisa(actor, c.delegacion_id):
                    raise ReglaNegocioError(
                        "Solo la supervisión puede reabrir "
                        "un compromiso realizado."
                    )

                if not observacion:
                    raise ReglaNegocioError(
                        "Indique el motivo de la reapertura."
                    )

            # Si el compromiso no tiene período, se intenta asignar
            # el correspondiente a su fecha comprometida.
            if (
                nuevo_estado == Compromiso.ESTADO_REALIZADO
                and c.periodo_id is None
            ):
                c.periodo = Periodo.objects.para_fecha(
                    c.fecha_comprometida
                )

            # Una solicitud vecinal no puede concluir sin una
            # configuración que permita medir su cumplimiento.
            if nuevo_estado == Compromiso.ESTADO_REALIZADO:
                _validar_item_solicitud_para_realizar(c)

            # Entrar o salir de Realizado modifica los resultados.
            toca_resultados = (
                Compromiso.ESTADO_REALIZADO in (
                    anterior,
                    nuevo_estado,
                )
            )

            if toca_resultados and _periodo_cerrado_con_item(c):
                raise ReglaNegocioError(
                    "El período está cerrado: el compromiso "
                    "no puede alterar sus resultados."
                )

            c.estado = nuevo_estado

            if observacion:
                c.observacion = observacion

            c.save(
                update_fields=[
                    "estado",
                    "observacion",
                    "periodo",
                ]
            )

            # Historial inalterable de la transición.
            CRUDHistorialTransiciones.registrar_cambio_estado(
                c,
                anterior,
                nuevo_estado,
                observacion,
                autor,
            )

            # Auditoría del cambio.
            auditar(
                actor,
                "CAMBIO_ESTADO_COMPROMISO",
                "compromiso",
                c.pk,
                anterior,
                json.dumps(
                    {
                        "estado": nuevo_estado,
                        "observacion": observacion,
                    },
                    ensure_ascii=False,
                ),
            )

            # Recalcular al realizar o reabrir.
            # El cálculo cuenta registros existentes, no incrementos
            # acumulativos, por lo que no duplica el avance.
            if toca_resultados:
                _recalcular(c)

            # Mantener sincronizado el estado de la solicitud vecinal.
            if sincronizar_solicitud and c.solicitud_vecinal_id:
                from .models import SolicitudVecinal

                solicitud = (
                    SolicitudVecinal.objects
                    .select_for_update()
                    .get(pk=c.solicitud_vecinal_id)
                )

                estados_compromisos = list(
                    solicitud.compromisos.values_list(
                        "estado",
                        flat=True,
                    )
                )

                if estados_compromisos and all(
                    estado == Compromiso.ESTADO_REALIZADO
                    for estado in estados_compromisos
                ):
                    estado_solicitud = (
                        SolicitudVecinal.ESTADO_CONCLUIDO
                    )

                elif Compromiso.ESTADO_EN_PROCESO in estados_compromisos:
                    estado_solicitud = (
                        SolicitudVecinal.ESTADO_PROCESO
                    )

                elif Compromiso.ESTADO_PENDIENTE in estados_compromisos:
                    estado_solicitud = (
                        SolicitudVecinal.ESTADO_PENDIENTE
                    )

                else:
                    estado_solicitud = (
                        SolicitudVecinal.ESTADO_CREADO
                    )

                if solicitud.estado_solicitud != estado_solicitud:
                    solicitud.estado_solicitud = estado_solicitud
                    solicitud.save(
                        update_fields=["estado_solicitud"]
                    )

            _notificar_crud(
                "compromiso",
                "actualizar",
                actor,
                c,
            )

        return c


    @staticmethod
    def reasignar_responsable(
        compromiso,
        nuevo_responsable,
        motivo,
        actor=None,
    ):
        _exigir_permiso(
            actor,
            "agenda.reasignar",
            "No tiene permiso para reasignar compromisos.",
        )

        motivo = (motivo or "").strip()

        if not motivo:
            raise ReglaNegocioError(
                "Debe indicar el motivo de la reasignación."
            )

        with transaction.atomic():
            c = Compromiso.objects.select_for_update().get(
                pk=compromiso.pk
            )

            if not supervisa(actor, c.delegacion_id):
                raise ReglaNegocioError(
                    "Solo la supervisión puede reasignar compromisos."
                )

            if c.realizado:
                raise ReglaNegocioError(
                    "No se puede reasignar un compromiso realizado."
                )

            if nuevo_responsable.pk == c.funcionario_id:
                raise ReglaNegocioError(
                    "El compromiso ya está asignado a ese funcionario."
                )

            if not funcionarios_asignables(actor).filter(
                pk=nuevo_responsable.pk
            ).exists():
                raise ReglaNegocioError(
                    "No puede reasignar a ese funcionario."
                )

            anterior = c.funcionario
            delegacion_anterior_id = c.delegacion_id
            anterior_snapshot = snapshot(c)

            c.funcionario = nuevo_responsable
            c.delegacion_id = nuevo_responsable.delegacion_id

            _validar_item(c)

            c.save(
                update_fields=[
                    "funcionario",
                    "delegacion",
                ]
            )

            CRUDHistorialTransiciones.registrar_cambio_estado(
                c,
                c.estado,
                c.estado,
                (
                    f"Reasignado de {anterior.nombre} "
                    f"a {nuevo_responsable.nombre}. "
                    f"Motivo: {motivo}"
                ),
                get_funcionario(actor),
            )

            auditar(
                actor,
                "REASIGNAR_COMPROMISO",
                "compromiso",
                c.pk,
                anterior_snapshot,
                snapshot(c),
            )

            # Notificar a la delegación nueva.
            _notificar_crud(
                "compromiso",
                "actualizar",
                actor,
                c,
                delegacion_id=c.delegacion_id,
            )

            # Si cambió de delegación, notificar también a la anterior.
            if delegacion_anterior_id != c.delegacion_id:
                _notificar_crud(
                    "compromiso",
                    "actualizar",
                    actor,
                    c,
                    delegacion_id=delegacion_anterior_id,
                )

        return c

    @staticmethod
    def controlar_plazos(delegacion=None, queryset=None, hoy=None):
        """Próximos a vencer, vencidos y realizados fuera de plazo (RF-019)."""
        hoy = hoy or timezone.localdate()
        qs = Compromiso.objects.all() if queryset is None else queryset
        if delegacion is not None:
            qs = qs.filter(delegacion=delegacion)
        dias = settings.SGR_DIAS_ALERTA_VENCIMIENTO
        realizados = qs.filter(estado=Compromiso.ESTADO_REALIZADO).prefetch_related("historial")
        return {
            "vencidos": qs.vencidos(hoy),
            "por_vencer": qs.por_vencer(hoy, dias),
            "realizados_fuera_de_plazo": [c for c in realizados if c.plazo == Compromiso.PLAZO_REALIZADO_FUERA],
            "dias_alerta": dias,
        }

    @staticmethod
    def resumen_colectivo(queryset):
        """
        Totales por funcionario y estado, con % realizado y % pendiente (RF-021).
        Sale del mismo queryset del detalle, por lo que los totales siempre coinciden (CA-06).
        """
        estados = [e for e, _ in Compromiso.ESTADOS]
        filas = defaultdict(lambda: dict.fromkeys(estados, 0))
        nombres = {}
        for c in queryset.values("funcionario_id", "funcionario__nombre", "estado"):
            filas[c["funcionario_id"]][c["estado"]] += 1
            nombres[c["funcionario_id"]] = c["funcionario__nombre"]

        def armar(nombre, conteo):
            total = sum(conteo.values())
            realizados = conteo[Compromiso.ESTADO_REALIZADO]
            pct = lambda n: (Decimal(n) / Decimal(total) * 100).quantize(Decimal("0.01")) if total else Decimal("0.00")
            return {"nombre": nombre, "por_estado": conteo, "total": total, "realizados": realizados,
                    "pct_realizado": pct(realizados), "pct_pendiente": pct(total - realizados) if total else Decimal("0.00")}

        resumen = [armar(nombres[pk], conteo) for pk, conteo in sorted(filas.items(), key=lambda x: nombres[x[0]])]
        total_estados = {e: sum(f["por_estado"][e] for f in resumen) for e in estados}
        return {"filas": resumen, "estados": estados, "total": armar("Total", total_estados)}
