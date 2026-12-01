
from io import BytesIO
from datetime import datetime
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone

from openpyxl import load_workbook

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    PageBreak,
)


def exportar_excel_a_pdf(request, vista_excel, titulo, nombre_archivo, *args, **kwargs):
    """
    Reutiliza la exportación Excel existente y la convierte
    en un informe PDF institucional.
    Conserva los filtros y permisos de la vista original.
    """

    respuesta_excel = vista_excel(request, *args, **kwargs)

    if respuesta_excel.status_code != 200:
        return respuesta_excel

    contenido = BytesIO(respuesta_excel.content)

    try:
        libro = load_workbook(contenido, data_only=True)
    except Exception:
        return HttpResponse(
            "No fue posible generar el informe PDF.",
            status=500,
        )

    salida = BytesIO()

    paginas = [
        A4,
        landscape(A4),
    ]

    ancho = landscape(A4)[0]
    alto = landscape(A4)[1]

    documento = SimpleDocTemplate(
        salida,
        pagesize=landscape(A4),
        rightMargin=13 * mm,
        leftMargin=13 * mm,
        topMargin=24 * mm,
        bottomMargin=19 * mm,
        title=titulo,
        author="Municipalidad de La Serena",
    )

    estilos = getSampleStyleSheet()

    estilos.add(ParagraphStyle(
        name="TituloSGR",
        parent=estilos["Title"],
        fontName="Helvetica-Bold",
        fontSize=17,
        leading=21,
        textColor=colors.HexColor("#8B1E2D"),
        alignment=TA_CENTER,
        spaceAfter=8,
    ))

    estilos.add(ParagraphStyle(
        name="CeldaSGR",
        parent=estilos["BodyText"],
        fontName="Helvetica",
        fontSize=7,
        leading=9,
        wordWrap="CJK",
    ))

    estilos.add(ParagraphStyle(
        name="EncabezadoSGR",
        parent=estilos["BodyText"],
        fontName="Helvetica-Bold",
        fontSize=7,
        leading=9,
        textColor=colors.white,
    ))

    elementos = []

    elementos.append(Paragraph(
        "MUNICIPALIDAD DE LA SERENA",
        estilos["Heading2"],
    ))

    elementos.append(Paragraph(
        "SISTEMA DE GESTIÓN DE RESULTADOS",
        estilos["Heading3"],
    ))

    elementos.append(Spacer(1, 8))

    elementos.append(Paragraph(
        escape(titulo),
        estilos["TituloSGR"],
    ))

    elementos.append(Paragraph(
        "Fecha de generación: "
        + timezone.localtime().strftime("%d/%m/%Y %H:%M"),
        estilos["Normal"],
    ))

    elementos.append(Spacer(1, 15))

    for indice, hoja in enumerate(libro.worksheets):
        filas = list(hoja.iter_rows(values_only=True))

        if not filas:
            continue

        if indice > 0:
            elementos.append(PageBreak())

        elementos.append(Paragraph(
            escape(hoja.title),
            estilos["Heading2"],
        ))

        elementos.append(Spacer(1, 7))

        datos = []

        for fila in filas:
            celdas = []

            for valor in fila:
                if valor is None:
                    texto = ""
                elif isinstance(valor, datetime):
                    texto = valor.strftime("%d/%m/%Y %H:%M")
                else:
                    texto = str(valor)

                celdas.append(Paragraph(
                    escape(texto).replace("\n", "<br/>"),
                    estilos["CeldaSGR"],
                ))

            datos.append(celdas)

        if not datos:
            continue

        max_columnas = max(len(fila) for fila in datos)

        for fila in datos:
            while len(fila) < max_columnas:
                fila.append(Paragraph("", estilos["CeldaSGR"]))

        tabla = Table(
            datos,
            repeatRows=1,
            hAlign="LEFT",
        )

        tabla.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0),
             colors.HexColor("#8B1E2D")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.35,
             colors.HexColor("#D5D5D5")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [
                colors.white,
                colors.HexColor("#F3F4F6"),
            ]),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))

        elementos.append(tabla)

    def pie_pagina(canvas, doc):
        canvas.saveState()

        canvas.setStrokeColor(colors.HexColor("#8B1E2D"))
        canvas.line(
            13 * mm,
            14 * mm,
            ancho - 13 * mm,
            14 * mm,
        )

        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#555555"))

        canvas.drawString(
            13 * mm,
            9 * mm,
            "Municipalidad de La Serena | Sistema de Gestión de Resultados",
        )

        canvas.drawRightString(
            ancho - 13 * mm,
            9 * mm,
            f"Página {doc.page}",
        )

        canvas.restoreState()

    documento.build(
        elementos,
        onFirstPage=pie_pagina,
        onLaterPages=pie_pagina,
    )

    respuesta = HttpResponse(
        salida.getvalue(),
        content_type="application/pdf",
    )

    respuesta["Content-Disposition"] = (
        f'attachment; filename="{nombre_archivo}"'
    )
    respuesta["Cache-Control"] = "private, no-store"

    return respuesta
