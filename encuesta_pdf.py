"""
Acta de resultados de encuesta (PDF) — OTESA Portal RRHH.

Genera un PDF con: la encuesta (pregunta, opciones, fechas), totales por opción,
detalle nominal de cada respuesta, huella digital SHA-256 de los datos y
espacios de firma. Función pura: no toca la base de datos.
"""
import hashlib
import io
import json
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle, KeepTogether)

TZ_MX = ZoneInfo("America/Mexico_City")


def parsear_opciones(raw) -> list:
    """`publicaciones.opciones` puede venir como lista, como texto JSON o como JSON dentro de JSON."""
    val = raw
    for _ in range(3):
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except Exception:
                return []
        else:
            break
    return [str(o) for o in val] if isinstance(val, list) else []


def limite_encuesta(fecha_limite):
    """Fin del día de fecha_limite en hora de México (misma regla que la base de datos)."""
    if not fecha_limite:
        return None
    d = date.fromisoformat(str(fecha_limite)[:10])
    return datetime.combine(d + timedelta(days=1), datetime.min.time(), tzinfo=TZ_MX)


def encuesta_abierta(encuesta: dict, ahora: datetime | None = None) -> bool:
    ahora = ahora or datetime.now(TZ_MX)
    lim = limite_encuesta(encuesta.get("fecha_limite"))
    return bool(encuesta.get("activo")) and (lim is None or ahora < lim)


def _fmt_fecha(ts) -> str:
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt.astimezone(TZ_MX).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(ts)[:16]


def huella_datos(encuesta: dict, votos: list) -> str:
    """SHA-256 de los datos esenciales (cualquier cambio posterior cambia la huella)."""
    canon = {
        "encuesta_id": encuesta.get("id"),
        "titulo": encuesta.get("titulo"),
        "contenido": encuesta.get("contenido"),
        "opciones": parsear_opciones(encuesta.get("opciones")),
        "fecha_limite": str(encuesta.get("fecha_limite") or "")[:10],
        "votos": sorted(
            [
                {"usuario_id": v.get("usuario_id"), "opcion": v.get("opcion_elegida"),
                 "area": v.get("area"), "created_at": str(v.get("created_at"))}
                for v in votos
            ],
            key=lambda x: (str(x["usuario_id"]), x["created_at"]),
        ),
    }
    return hashlib.sha256(json.dumps(canon, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def generar_pdf_encuesta(encuesta: dict, votos: list, empresa_nombre: str,
                         universo: int | None = None, incluir_rfc: bool = False,
                         generado_por: str = "") -> bytes:
    """
    encuesta: id, titulo, contenido, opciones, fecha_limite, activo, created_at
    votos:    usuario_id, opcion_elegida, area, created_at, usuarios{nombre_completo, rfc_empleado}
    universo: trabajadores a quienes iba dirigida (para mostrar participación)
    """
    ahora = datetime.now(TZ_MX)
    abierta = encuesta_abierta(encuesta, ahora)
    opciones = parsear_opciones(encuesta.get("opciones"))
    # Opciones que aparecen en votos pero no en la lista (por si se editó la encuesta)
    for v in votos:
        o = v.get("opcion_elegida")
        if o and o not in opciones:
            opciones.append(o)

    total = len(votos)
    conteo = {o: 0 for o in opciones}
    for v in votos:
        conteo[v.get("opcion_elegida")] = conteo.get(v.get("opcion_elegida"), 0) + 1

    huella = huella_datos(encuesta, votos)

    base = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=base["Title"], fontSize=16, leading=20, spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=base["Heading2"], fontSize=11.5, spaceBefore=10, spaceAfter=4)
    txt = ParagraphStyle("txt", parent=base["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("small", parent=txt, fontSize=8, leading=10, textColor=colors.HexColor("#444444"))
    mono = ParagraphStyle("mono", parent=small, fontName="Courier", fontSize=7.5, leading=9.5)
    celda = ParagraphStyle("celda", parent=txt, fontSize=8.5, leading=10.5)

    story = []
    story.append(Paragraph("ACTA DE RESULTADOS DE ENCUESTA", h1))
    story.append(Paragraph(empresa_nombre, txt))
    if abierta:
        story.append(Paragraph(
            "<font color='#B00020'><b>RESULTADO PARCIAL: la encuesta sigue abierta.</b> "
            "Este documento no es definitivo.</font>", txt))
    story.append(Spacer(1, 6))

    story.append(Paragraph("Datos de la encuesta", h2))
    ficha = [
        ["Título", Paragraph(str(encuesta.get("titulo") or "—"), celda)],
        ["Descripción", Paragraph(str(encuesta.get("contenido") or "—"), celda)],
        ["Opciones", Paragraph(" · ".join(opciones) or "—", celda)],
        ["Publicada", _fmt_fecha(encuesta.get("created_at"))],
        ["Fecha límite", str(encuesta.get("fecha_limite") or "")[:10] or "Sin fecha límite"],
        ["Estado", "Abierta" if abierta else "Cerrada"],
        ["Modalidad", "Respuestas NOMINALES (se registran con el nombre del trabajador)"],
    ]
    t = Table(ficha, colWidths=[3.2 * cm, 14 * cm])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#CCCCCC")),
    ]))
    story.append(t)

    story.append(Paragraph("Resultados", h2))
    part = f"{total} respuesta(s)"
    if universo:
        part += f" de {universo} trabajador(es) convocado(s) ({total / universo * 100:.1f}%)"
    story.append(Paragraph(part, txt))
    filas = [["Opción", "Respuestas", "%"]]
    for o in opciones:
        n = conteo.get(o, 0)
        filas.append([Paragraph(o, celda), str(n), f"{(n / total * 100) if total else 0:.1f}%"])
    filas.append(["Total", str(total), "100%" if total else "0%"])
    tr = Table(filas, colWidths=[10 * cm, 3.5 * cm, 3.5 * cm], repeatRows=1)
    tr.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#BBBBBB")),
    ]))
    story.append(tr)

    story.append(Paragraph("Detalle por trabajador", h2))
    cab = ["#", "Trabajador"] + (["RFC"] if incluir_rfc else []) + ["Área", "Respuesta", "Fecha y hora"]
    detalle = [cab]
    ordenados = sorted(votos, key=lambda v: str(v.get("created_at")))
    for i, v in enumerate(ordenados, 1):
        u = v.get("usuarios") or {}
        fila = [str(i), Paragraph(u.get("nombre_completo") or "Desconocido", celda)]
        if incluir_rfc:
            fila.append(u.get("rfc_empleado") or "—")
        fila += [Paragraph(v.get("area") or "—", celda), Paragraph(str(v.get("opcion_elegida") or "—"), celda),
                 _fmt_fecha(v.get("created_at"))]
        detalle.append(fila)
    if len(detalle) == 1:
        detalle.append(["—", "Sin respuestas registradas"] + [""] * (len(cab) - 2))
    anchos = ([0.8, 5.6, 3.2, 3.0, 2.6, 2.8] if incluir_rfc else [0.8, 6.4, 3.6, 3.4, 3.0])
    td = Table(detalle, colWidths=[a * cm for a in anchos], repeatRows=1)
    td.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F5F8")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#BBBBBB")),
    ]))
    story.append(td)

    cierre = [
        Paragraph("Integridad del documento", h2),
        Paragraph("Huella digital SHA-256 de los datos de la encuesta y de cada respuesta. Si cualquier dato "
                  "cambia después de emitir esta acta, la huella cambia.", small),
        Spacer(1, 3),
        Paragraph(huella, mono),
        Spacer(1, 3),
        Paragraph(f"Emitida el {ahora.strftime('%d/%m/%Y %H:%M')} (hora del centro de México)"
                  + (f" por {generado_por}" if generado_por else "") + ".", small),
        Spacer(1, 26),
    ]
    firmas = Table(
        [["______________________________", "______________________________"],
         ["Por la empresa (Recursos Humanos)", "Por el Sindicato (recibe y da fe)"],
         ["Nombre:", "Nombre:"], ["Fecha:", "Fecha:"]],
        colWidths=[8.5 * cm, 8.5 * cm])
    firmas.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                                ("TOPPADDING", (0, 2), (-1, -1), 8)]))
    story.append(KeepTogether(cierre + [firmas]))

    def pie(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(2 * cm, 1.2 * cm, f"Huella: {huella[:16]}…  |  {empresa_nombre}")
        canvas.drawRightString(letter[0] - 2 * cm, 1.2 * cm, f"Página {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=2 * cm, rightMargin=2 * cm,
                            topMargin=1.8 * cm, bottomMargin=2 * cm,
                            title=f"Acta de encuesta - {encuesta.get('titulo', '')}", author=empresa_nombre)
    doc.build(story, onFirstPage=pie, onLaterPages=pie)
    return buf.getvalue()
