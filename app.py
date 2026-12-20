# -*- coding: utf-8 -*-
# ============================================================
# OTESA - Portal Web de RRHH
# Versión: 6.0 — Conectado a Supabase + OneSignal
#
# Funciones principales:
#   1. Login con contraseña de admin
#   2. Carga masiva de PDFs de nómina + notificación push
#   3. Panel de estado de firmas
#   4. Envío de alertas a empleados pendientes
#   5. Bitácora de envíos
#   6. Alta de nuevo personal (email opcional)
#   7. Resultados de encuestas
#   8. Mis Documentos
#   9. Publicaciones (Avisos, Encuestas, Documentos)
# ============================================================

import streamlit as st
import pandas as pd
import re
import io
import json
import threading
import time
import urllib.request
import urllib.parse
import base64
from datetime import datetime, date
from pypdf import PdfReader
from supabase import create_client, Client
from encuesta_pdf import generar_pdf_encuesta

# ==========================================
# HEARTBEAT — mantiene la app despierta
# ==========================================
def _heartbeat():
    while True:
        time.sleep(300)
        try:
            urllib.request.urlopen(
                "https://otesa-app-rrhh-ojgssfmvavqwddbdtkt7ut.streamlit.app",
                timeout=10
            )
        except:
            pass

_hb_thread = threading.Thread(target=_heartbeat, daemon=True)
_hb_thread.start()

# ==========================================
# CONFIGURACIÓN
# ==========================================
SUPABASE_URL        = "https://msiulyfrohijawawwmrf.supabase.co"
SUPABASE_KEY        = st.secrets["SUPABASE_SERVICE_KEY"]
PASSWORD_ADMIN      = st.secrets["PASSWORD_ADMIN"]
RFC_EMPRESA         = "OTE2107019N1"
BUCKET_RECIBOS      = "recibos-nomina"
CARPETA_ORIGINALES  = "originales"
ONESIGNAL_APP_ID    = st.secrets.get("ONESIGNAL_APP_ID", "")
ONESIGNAL_API_KEY   = st.secrets.get("ONESIGNAL_API_KEY", "")

st.set_page_config(
    page_title="OTESA - Portal RRHH",
    page_icon="📋",
    layout="wide"
)

# ==========================================
# CLIENTE SUPABASE
# ==========================================
@st.cache_resource
def get_supabase() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)

supabase = get_supabase()

# ==========================================
# SESSION STATE
# ==========================================
if "admin" not in st.session_state:
    st.session_state.admin = False
if "uploader_key" not in st.session_state:
    st.session_state.uploader_key = 0

# ==========================================
# FUNCIONES
# ==========================================
def enviar_notificacion_onesignal(titulo: str, mensaje: str, segmento: str = "All") -> bool:
    if not ONESIGNAL_APP_ID or not ONESIGNAL_API_KEY:
        return False
    payload = {
        "app_id":            ONESIGNAL_APP_ID,
        "included_segments": [segmento],
        "headings":          {"es": titulo, "en": titulo},
        "contents":          {"es": mensaje, "en": mensaje},
    }
    req = urllib.request.Request(
        "https://onesignal.com/api/v1/notifications",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type":  "application/json",
            "Authorization": f"Bearer {ONESIGNAL_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        st.error(f"OneSignal HTTP Error: {e.code} — {e.read().decode()}")
        return False
    except Exception as e:
        st.error(f"OneSignal Error: {e}")
        return False


def extraer_datos_pdf(pdf_bytes: bytes) -> dict:
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        # Leer todas las páginas por si el periodo está en la segunda
        text = "\n".join(
            page.extract_text() or "" for page in reader.pages
        )
        lines = text.split('\n')

        todos_rfcs = re.findall(r'[A-Z&Ñ]{3,4}\s*\d{6}\s*[A-Z0-9]{3}', text)
        rfc_final  = "DESCONOCIDO"
        for rfc in todos_rfcs:
            clean = rfc.replace(" ", "").strip()
            if clean != RFC_EMPRESA:
                rfc_final = clean
                break

        nombre_final = "Colaborador"
        if rfc_final != "DESCONOCIDO":
            idx_rfc = -1
            for i, line in enumerate(lines):
                if rfc_final in line.replace(" ", ""):
                    idx_rfc = i
                    break
            if idx_rfc != -1:
                candidatos = [
                    lines[idx_rfc].replace(rfc_final, "").strip(),
                    lines[idx_rfc - 1].strip() if idx_rfc > 0 else "",
                    lines[idx_rfc + 1].strip() if idx_rfc < len(lines) - 1 else "",
                ]
                for cand in candidatos:
                    if len(cand) > 7 and any(c.isalpha() for c in cand):
                        if "RFC" not in cand and "CURP" not in cand:
                            nombre_final = cand
                            break

        semana   = 0
        año      = datetime.now().year
        periodo  = ""
        tipo_nom = "SEMANAL"   # SEMANAL | AGUINALDO | VACACIONES | ESPECIAL

        # ── Intentos de extracción del periodo ──────────────────────────
        # Patrón 1 (CONTPAQi clásico): "Periodo: 41  41  Semanal  07/Oct/2026"
        m = re.search(
            r'Periodo[:\s]+(\d+)\s+\d+\s+Semanal\s+(\d{2}/\w+/\d{4})',
            text, re.IGNORECASE
        )
        if m:
            semana  = int(m.group(1))
            fecha_s = m.group(2)
            año     = int(fecha_s.split("/")[-1])
            periodo = f"Semana_{semana}"

        # Patrón 2 (variante sin espacio doble): "Periodo:41 41 Semanal 07/Oct/2026"
        if not semana:
            m = re.search(
                r'Periodo[:\s]*(\d+)\s+\d*\s*Semanal\s+\d{2}/\w+/(\d{4})',
                text, re.IGNORECASE
            )
            if m:
                semana = int(m.group(1))
                año    = int(m.group(2))
                periodo = f"Semana_{semana}"

        # Patrón 3: "Semana 41" o "Sem. 41" suelto en el texto
        if not semana:
            m = re.search(r'Sem(?:ana)?\.?\s*(\d{1,2})\b', text, re.IGNORECASE)
            if m:
                semana  = int(m.group(1))
                periodo = f"Semana_{semana}"

        # Patrón 4: Aguinaldo / PTU / Vacaciones (recibos especiales de fin de año)
        if not semana:
            if re.search(r'aguinaldo', text, re.IGNORECASE):
                tipo_nom = "AGUINALDO"
                semana   = 53          # Convención: semana 53 = aguinaldo
                periodo  = f"Aguinaldo_{año}"
            elif re.search(r'vacacion|vacation', text, re.IGNORECASE):
                tipo_nom = "VACACIONES"
                semana   = 54          # Convención: semana 54 = vacaciones
                periodo  = f"Vacaciones_{año}"
            elif re.search(r'prima vacacional', text, re.IGNORECASE):
                tipo_nom = "PRIMA_VAC"
                semana   = 55          # Convención: semana 55 = prima vacacional
                periodo  = f"PrimaVac_{año}"

        # Extraer año de cualquier fecha en el texto si aún no se obtuvo
        if año == datetime.now().year and not semana:
            m_año = re.search(r'\b(202[4-9]|203\d)\b', text)
            if m_año:
                año = int(m_año.group(1))

        monto = 0.0
        match_neto = re.search(r'Neto del recibo\s*\$\s*([\d,]+\.\d{2})', text)
        if match_neto:
            monto = float(match_neto.group(1).replace(",", ""))

        return {
            "rfc":      rfc_final,
            "nombre":   nombre_final,
            "semana":   semana,
            "año":      año,
            "periodo":  periodo,
            "monto":    monto,
            "tipo_nom": tipo_nom,
            "texto_raw": text[:300],  # para debug en portal
        }
    except Exception as e:
        return {"error": str(e)}


def buscar_usuario_por_rfc(rfc: str, empresa_id: str) -> dict | None:
    try:
        resp = supabase.table("usuarios") \
            .select("id, nombre_completo, email, area") \
            .eq("rfc_empleado", rfc) \
            .eq("empresa_id", empresa_id) \
            .ilike("estado", "ACTIVO") \
            .single() \
            .execute()
        return resp.data
    except:
        return None


def subir_pdf_storage(pdf_bytes: bytes, nombre_archivo: str) -> str | None:
    try:
        path = f"{CARPETA_ORIGINALES}/{nombre_archivo}"
        supabase.storage.from_(BUCKET_RECIBOS).upload(
            path,
            pdf_bytes,
            file_options={"content-type": "application/pdf", "upsert": "true"}
        )
        return supabase.storage.from_(BUCKET_RECIBOS).get_public_url(path)
    except Exception as e:
        st.error(f"Error subiendo {nombre_archivo}: {e}")
        return None


def crear_recibo_supabase(empresa_id: str, usuario_id: str, datos: dict, pdf_url: str, nombre_empleado: str) -> tuple[bool, str]:
    """
    Retorna (éxito, mensaje).
    Usa upsert para que re-subir un recibo de la misma semana actualice el PDF
    en lugar de fallar con constraint de duplicado.
    """
    try:
        res = supabase.table("recibos").upsert(
            {
                "empresa_id":      empresa_id,
                "usuario_id":      usuario_id,
                "periodo":         datos["periodo"],
                "semana":          datos["semana"],
                "año":             datos["año"],
                "monto":           datos["monto"],
                "pdf_url":         pdf_url,
                "estado":          "PENDIENTE",
                "nombre_empleado": nombre_empleado,
                "rfc":             datos["rfc"],
            },
            on_conflict="usuario_id,semana,año"   # actualiza si ya existe
        ).execute()
        rid = res.data[0].get("id") if getattr(res, "data", None) else None
        return True, (rid or "ok")
    except Exception as e:
        msg = str(e)
        return False, msg


# ==========================================
# ENVÍO DEL RECIBO POR CORREO (al publicar) — PDF adjunto
# ==========================================
EMAIL_RE = re.compile(r"^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$", re.IGNORECASE)
TIPO_ENVIO_PUBLICADO = "RECIBO_PUBLICADO"


def titulo_recibo(datos: dict) -> str:
    """Título legible según lo leído del PDF (semana, aguinaldo, vacaciones...)."""
    tipo = datos.get("tipo_nom", "SEMANAL")
    año  = datos.get("año", "")
    if tipo == "AGUINALDO":
        return f"Aguinaldo {año}"
    if tipo == "VACACIONES":
        return f"Vacaciones {año}"
    if tipo == "PRIMA_VAC":
        return f"Prima vacacional {año}"
    return f"Semana {datos.get('semana')} de {año}"


def registrar_envio_log(empresa_id, usuario_id, recibo_id, destinatario, tipo, estado, detalle):
    """Bitácora. publicacion_id=None explícito: su default aleatorio rompe la FK."""
    try:
        supabase.table("envios_log").insert({
            "empresa_id":     empresa_id,
            "usuario_id":     usuario_id,
            "recibo_id":      recibo_id if recibo_id and recibo_id != "ok" else None,
            "publicacion_id": None,
            "destinatario":   destinatario,
            "tipo":           tipo,
            "estado":         estado,
            "detalle":        (detalle or "")[:300],
            "intento":        1,
        }).execute()
    except Exception as e:
        st.warning(f"No se pudo guardar la bitácora de envío: {e}")


def ya_se_envio_publicado(recibo_id: str) -> bool:
    if not recibo_id or recibo_id == "ok":
        return False
    try:
        r = supabase.table("envios_log").select("id") \
            .eq("recibo_id", recibo_id).eq("tipo", TIPO_ENVIO_PUBLICADO) \
            .eq("estado", "EXITOSO").limit(1).execute()
        return bool(r.data)
    except Exception:
        return False


def enviar_recibo_resend(email: str, nombre: str, rfc: str, titulo: str,
                         pdf_bytes: bytes, nombre_archivo: str) -> tuple[bool, str]:
    resend_key = st.secrets.get("RESEND_KEY", "")
    if not resend_key:
        return False, "Falta RESEND_KEY en secrets"
    texto = (
        f"Estimado(a) {nombre},\n\n"
        f"Ya está disponible tu recibo de nómina: {titulo}. "
        f"Lo encuentras adjunto a este correo y también en la app OTESA Nómina.\n\n"
        f"Recuerda firmarlo desde la app. Cuando lo firmes recibirás una copia firmada en este mismo correo.\n\n"
        f"Atentamente,\nRecursos Humanos\nOperadora de Trajes Españoles"
    )
    payload = {
        "from":    "OTESA Nómina <nomina@trajesespanoles.mx>",
        "to":      [email],
        "subject": f"Recibo de Nómina - {rfc} - {titulo}",
        "text":    texto,
        "attachments": [{
            "filename": nombre_archivo if nombre_archivo.lower().endswith(".pdf") else f"{nombre_archivo}.pdf",
            "content":  base64.b64encode(pdf_bytes).decode("ascii"),
        }],
    }
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {resend_key}",
                 "User-Agent": "OTESA-Nomina-Portal/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return (resp.status == 200), f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        try:
            cuerpo = e.read().decode("utf-8", "ignore")[:150]
        except Exception:
            cuerpo = ""
        return False, f"HTTP {e.code} {cuerpo}"
    except Exception as e:
        return False, str(e)[:200]


def obtener_empresa(empresa_id: str) -> dict | None:
    try:
        resp = supabase.table("empresas") \
            .select("*") \
            .eq("id", empresa_id) \
            .single() \
            .execute()
        return resp.data
    except:
        return None


def obtener_status_recibos(empresa_id: str) -> pd.DataFrame:
    try:
        resp = supabase.table("recibos") \
            .select("nombre_empleado, rfc, periodo, semana, monto, estado, fecha_firma") \
            .eq("empresa_id", empresa_id) \
            .order("semana", desc=True) \
            .execute()
        if resp.data:
            df = pd.DataFrame(resp.data)
            df["estado"] = df["estado"].apply(
                lambda x: "✅ FIRMADO" if x in ["FIRMADO", "ENVIADO"] else "❌ PENDIENTE"
            )
            return df
        return pd.DataFrame()
    except:
        return pd.DataFrame()


def enviar_alerta_resend(email_empleado: str, nombre_empleado: str, periodo: str) -> bool:
    resend_key = st.secrets.get("RESEND_KEY", "")
    if not resend_key:
        return False

    payload = {
        "from":    "OTESA Nómina <nomina@trajesespanoles.mx>",
        "to":      [email_empleado],
        "subject": f"Recibo de Nómina Pendiente - {periodo}",
        "text":    f"Estimado(a) {nombre_empleado},\n\nTienes un recibo de nómina pendiente de firma correspondiente al período {periodo}.\n\nPor favor abre la app OTESA Nómina para firmarlo.\n\nAtentamente,\nRecursos Humanos\nOperadora de Trajes Españoles",
    }

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type":  "application/json",
            "Authorization": f"Bearer {resend_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status == 200
    except:
        return False


def subir_archivo_publicaciones(archivo_bytes: bytes, nombre_archivo: str, content_type: str) -> str | None:
    try:
        path = f"publicaciones/{nombre_archivo}"
        supabase.storage.from_("publicaciones").upload(
            path,
            archivo_bytes,
            file_options={"content-type": content_type, "upsert": "true"}
        )
        return supabase.storage.from_("publicaciones").get_public_url(path)
    except Exception as e:
        st.error(f"Error subiendo archivo: {e}")
        return None


def es_imagen(url: str) -> bool:
    return any(url.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".webp", ".gif"])


BUCKET_DOCS_PERSONALES = "documentos-personales"


def url_firmada_si_privado(url: str, segundos: int = 600) -> str:
    """Los documentos personales viven en un bucket PRIVADO: se abren con un enlace
    firmado temporal (10 min). Las URLs de otros buckets públicos se devuelven igual."""
    marca = f"/object/public/{BUCKET_DOCS_PERSONALES}/"
    if not url or marca not in url:
        return url
    path = urllib.parse.unquote(url.split(marca, 1)[1].split("?")[0])
    try:
        r = supabase.storage.from_(BUCKET_DOCS_PERSONALES).create_signed_url(path, segundos)
        return r.get("signedURL") or r.get("signedUrl") or url
    except Exception:
        return url


def obtener_areas(empresa_id: str) -> list:
    try:
        resp = supabase.table("usuarios") \
            .select("area") \
            .eq("empresa_id", empresa_id) \
            .eq("estado", "ACTIVO") \
            .execute()
        areas = sorted(list(set([u["area"] for u in resp.data if u.get("area")])))
        return areas
    except:
        return []


# ==========================================
# SIDEBAR — LOGIN
# ==========================================
with st.sidebar:
    st.image("https://msiulyfrohijawawwmrf.supabase.co/storage/v1/object/public/logos-empresas/otesa_logo.png", width=150)
    st.title("OTESA - RRHH")
    st.divider()

    if not st.session_state.admin:
        pwd = st.text_input("Contraseña de acceso", type="password")
        if st.button("Entrar", type="primary"):
            if pwd == PASSWORD_ADMIN:
                st.session_state.admin = True
                st.rerun()
            else:
                st.error("Contraseña incorrecta")
    else:
        st.success("✅ Sesión activa")
        st.divider()
        empresa_id_input = st.text_input(
            "ID de empresa",
            value=st.secrets.get("EMPRESA_ID", ""),
            help="UUID de la empresa en Supabase"
        )
        st.session_state.empresa_id = empresa_id_input

        if st.button("🔒 Cerrar Sesión"):
            st.session_state.admin = False
            st.rerun()

# ==========================================
# PANEL PRINCIPAL
# ==========================================
if not st.session_state.admin:
    st.title("🔐 Portal de Recursos Humanos")
    st.info("Ingresa tu contraseña en el panel lateral para acceder.")
    st.stop()

empresa_id = st.session_state.get("empresa_id", "")
if not empresa_id:
    st.warning("⚠️ Ingresa el ID de empresa en el panel lateral.")
    st.stop()

empresa = obtener_empresa(empresa_id)
nombre_empresa = empresa["nombre_comercial"] if empresa else "Empresa"

st.title(f"📋 Panel RRHH — {nombre_empresa}")
st.divider()

tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs([
    "📂 Carga Masiva",
    "🚨 Estado de Firmas",
    "📧 Alertas",
    "📊 Bitácora",
    "👤 Alta de Personal",
    "🗳️ Encuestas",
    "📁 Mis Documentos",
    "📢 Publicaciones",
])

# ==========================================
# TAB 1 — CARGA MASIVA
# ==========================================
with tab1:
    st.subheader("Carga masiva de recibos de nómina")
    st.caption("Sube los PDFs generados por CONTPAQi. El sistema asignará cada recibo al empleado correspondiente automáticamente.")

    # ── Último recibo subido ──────────────────────────────────────────
    try:
        resp_ultimo = supabase.table("recibos") \
            .select("periodo, semana, año, nombre_empleado, estado, created_at") \
            .eq("empresa_id", empresa_id) \
            .order("created_at", desc=True) \
            .limit(1) \
            .execute()
        if resp_ultimo.data:
            u = resp_ultimo.data[0]
            fecha_carga = u["created_at"][:10] if u.get("created_at") else "—"
            st.info(
                f"📌 **Último recibo subido:** {u.get('periodo','—')}  |  "
                f"Empleado: {u.get('nombre_empleado','—')}  |  "
                f"Estado: {u.get('estado','—')}  |  "
                f"Fecha carga: {fecha_carga}"
            )
    except:
        pass

    col_limpiar, col_nota = st.columns([1, 3])
    with col_limpiar:
        if st.button("🧹 Limpiar archivos"):
            st.session_state.uploader_key += 1
            st.rerun()
    with col_nota:
        st.caption("ℹ️ Semanas 1–52 = nómina semanal  |  Semana 53 = Aguinaldo  |  Semana 54 = Vacaciones  |  Semana 55 = Prima Vacacional")

    uploaded_files = st.file_uploader(
        "Selecciona los PDFs de nómina",
        type=["pdf"],
        accept_multiple_files=True,
        key=f"uploader_{st.session_state.uploader_key}"
    )

    if uploaded_files:
        st.info(f"📄 {len(uploaded_files)} archivo(s) seleccionado(s)")

        enviar_correo = st.checkbox(
            "📧 Enviar cada recibo por correo al trabajador (PDF adjunto)",
            value=False,
            help="Se envía al correo registrado del trabajador. Si no tiene correo válido NO se envía; queda en la bitácora."
        )
        correo_prueba = ""
        if enviar_correo:
            correo_prueba = st.text_input(
                "Modo prueba: enviar TODOS los correos solo a esta dirección (déjalo vacío para enviar a cada trabajador)",
                value="",
                placeholder="tu_correo@ejemplo.com"
            ).strip()
            if correo_prueba and not EMAIL_RE.match(correo_prueba):
                st.error("El correo de prueba no tiene formato válido; no se enviará ningún correo.")
                enviar_correo = False
            elif correo_prueba:
                st.warning(f"🧪 MODO PRUEBA: todos los correos irán a {correo_prueba}")
            else:
                st.warning("⚠️ Los correos irán a cada trabajador.")

        col_btn1, col_btn2 = st.columns([2, 1])
        with col_btn1:
            procesar = st.button("🚀 Procesar y Subir Recibos", type="primary")
        with col_btn2:
            notificar = st.button("🔔 Notificar Empleados")

        if notificar:
            ok = enviar_notificacion_onesignal(
                "📄 Nuevo recibo de nómina",
                "Tienes un recibo de nómina pendiente de firma. Ábrelo en la app OTESA Nómina."
            )
            if ok:
                st.success("✅ Notificación enviada a todos los empleados")
            else:
                st.error("❌ Error al enviar notificación")

        if procesar:
            resultados = []
            progress   = st.progress(0)
            status     = st.empty()

            for i, archivo in enumerate(uploaded_files):
                status.text(f"Procesando {archivo.name}...")
                pdf_bytes = archivo.read()

                datos = extraer_datos_pdf(pdf_bytes)
                if "error" in datos:
                    resultados.append({
                        "Archivo":  archivo.name,
                        "Estado":   "❌ Error al leer PDF",
                        "RFC":      "-",
                        "Empleado": "-",
                        "Semana":   "-",
                        "Período":  "-",
                        "Monto":    "-",
                    })
                    continue

                # ── Alerta si semana=0 (regex no encontró el periodo) ──
                if datos["semana"] == 0:
                    with st.expander(f"⚠️ {archivo.name} — No se detectó semana. Ver texto extraído"):
                        st.text(datos.get("texto_raw", "Sin texto"))
                    resultados.append({
                        "Archivo":  archivo.name,
                        "Estado":   "⚠️ No se detectó semana (revisar PDF)",
                        "RFC":      datos["rfc"],
                        "Empleado": datos["nombre"],
                        "Semana":   "0 — sin detectar",
                        "Período":  datos["periodo"] or "—",
                        "Monto":    f"${datos['monto']:,.2f}",
                    })
                    continue

                usuario = buscar_usuario_por_rfc(datos["rfc"], empresa_id)
                if not usuario:
                    resultados.append({
                        "Archivo":  archivo.name,
                        "Estado":   f"⚠️ RFC no encontrado: {datos['rfc']}",
                        "RFC":      datos["rfc"],
                        "Empleado": datos["nombre"],
                        "Semana":   datos["semana"],
                        "Período":  datos["periodo"],
                        "Monto":    f"${datos['monto']:,.2f}",
                    })
                    continue

                pdf_url = subir_pdf_storage(pdf_bytes, archivo.name)
                if not pdf_url:
                    resultados.append({
                        "Archivo":  archivo.name,
                        "Estado":   "❌ Error al subir a Storage",
                        "RFC":      datos["rfc"],
                        "Empleado": usuario["nombre_completo"],
                        "Semana":   datos["semana"],
                        "Período":  datos["periodo"],
                        "Monto":    f"${datos['monto']:,.2f}",
                    })
                    continue

                ok, msg = crear_recibo_supabase(
                    empresa_id,
                    usuario["id"],
                    datos,
                    pdf_url,
                    usuario["nombre_completo"]
                )

                estado_txt = "✅ Cargado correctamente"
                if not ok:
                    estado_txt = f"❌ Error al crear recibo: {msg[:80]}"

                # ── Envío por correo (opcional) ──
                correo_txt = "—"
                if ok and enviar_correo:
                    recibo_id   = msg
                    en_prueba   = bool(correo_prueba)
                    tipo_log    = TIPO_ENVIO_PUBLICADO + ("_PRUEBA" if en_prueba else "")
                    email_trab  = (usuario.get("email") or "").strip()
                    destino     = correo_prueba if en_prueba else email_trab
                    if not en_prueba and not email_trab:
                        registrar_envio_log(empresa_id, usuario["id"], recibo_id, None, tipo_log,
                                            "SIN_CORREO", "El trabajador no tiene correo")
                        correo_txt = "⚠️ Sin correo"
                    elif not EMAIL_RE.match(destino):
                        registrar_envio_log(empresa_id, usuario["id"], recibo_id, destino, tipo_log,
                                            "CORREO_INVALIDO", "Formato de correo inválido")
                        correo_txt = "⚠️ Correo inválido"
                    elif not en_prueba and ya_se_envio_publicado(recibo_id):
                        correo_txt = "↩️ Ya enviado antes"
                    else:
                        ok_mail, det = enviar_recibo_resend(
                            destino, usuario["nombre_completo"], datos["rfc"],
                            titulo_recibo(datos), pdf_bytes, archivo.name
                        )
                        registrar_envio_log(empresa_id, usuario["id"], recibo_id, destino, tipo_log,
                                            "EXITOSO" if ok_mail else "FALLIDO", det)
                        correo_txt = "📧 Enviado" if ok_mail else f"❌ Falló: {det[:40]}"
                        time.sleep(0.6)   # Resend: ~2 envíos/seg

                resultados.append({
                    "Archivo":  archivo.name,
                    "Estado":   estado_txt,
                    "RFC":      datos["rfc"],
                    "Empleado": usuario["nombre_completo"],
                    "Semana":   datos["semana"],
                    "Período":  datos["periodo"],
                    "Monto":    f"${datos['monto']:,.2f}",
                    "Correo":   correo_txt,
                })

                progress.progress((i + 1) / len(uploaded_files))

            status.text("✅ Proceso completado")
            st.dataframe(pd.DataFrame(resultados), use_container_width=True)

            exitosos = sum(1 for r in resultados if "✅" in r["Estado"])
            problemas = sum(1 for r in resultados if "⚠️" in r["Estado"])
            errores   = sum(1 for r in resultados if "❌" in r["Estado"])

            col_res1, col_res2, col_res3 = st.columns(3)
            col_res1.metric("✅ Exitosos", exitosos)
            col_res2.metric("⚠️ Advertencias", problemas)
            col_res3.metric("❌ Errores", errores)

            if exitosos > 0:
                st.divider()
                if st.button("🔔 Notificar a empleados que tienen nuevo recibo", type="primary"):
                    ok_push = enviar_notificacion_onesignal(
                        "📄 Nuevo recibo de nómina",
                        f"Tienes {exitosos} recibo(s) de nómina pendiente(s) de firma. Ábrelos en la app OTESA Nómina."
                    )
                    if ok_push:
                        st.success("✅ Notificación push enviada a todos los empleados")
                    else:
                        st.error("❌ Error al enviar notificación push")


# ==========================================
# TAB 2 — ESTADO DE FIRMAS
# ==========================================
with tab2:
    st.subheader("Estado de firmas de recibos")

    col1, col2 = st.columns([3, 1])
    with col2:
        if st.button("🔄 Actualizar"):
            st.rerun()

    df_status = obtener_status_recibos(empresa_id)

    if not df_status.empty:
        total      = len(df_status)
        firmados   = len(df_status[df_status["estado"] == "✅ FIRMADO"])
        pendientes = total - firmados

        m1, m2, m3 = st.columns(3)
        m1.metric("Total recibos", total)
        m2.metric("Firmados", firmados)
        m3.metric("Pendientes", pendientes)

        st.divider()

        filtro = st.selectbox("Filtrar por estado", ["Todos", "Pendientes", "Firmados"])
        if filtro == "Pendientes":
            df_status = df_status[df_status["estado"] == "❌ PENDIENTE"]
        elif filtro == "Firmados":
            df_status = df_status[df_status["estado"] == "✅ FIRMADO"]

        st.dataframe(
            df_status.rename(columns={
                "nombre_empleado": "Empleado",
                "rfc":             "RFC",
                "periodo":         "Período",
                "semana":          "Semana",
                "monto":           "Monto",
                "estado":          "Estado",
                "fecha_firma":     "Fecha Firma",
            }),
            use_container_width=True
        )
    else:
        st.info("No hay recibos registrados para esta empresa.")


# ==========================================
# TAB 3 — ALERTAS
# ==========================================
with tab3:
    st.subheader("Enviar alertas a empleados con recibos pendientes")

    df_status = obtener_status_recibos(empresa_id)

    if not df_status.empty:
        pendientes_df = df_status[df_status["estado"] == "❌ PENDIENTE"]

        if not pendientes_df.empty:
            st.warning(f"⚠️ {len(pendientes_df)} empleado(s) con recibos pendientes")
            st.dataframe(pendientes_df[["nombre_empleado", "rfc", "periodo"]].rename(columns={
                "nombre_empleado": "Empleado",
                "rfc":             "RFC",
                "periodo":         "Período",
            }), use_container_width=True)

            st.divider()

            col_a1, col_a2 = st.columns(2)
            with col_a1:
                if st.button("📧 Enviar Alerta por Email", type="primary"):
                    enviados = 0
                    errores  = 0
                    for _, row in pendientes_df.iterrows():
                        try:
                            resp = supabase.table("usuarios") \
                                .select("email, nombre_completo") \
                                .eq("rfc_empleado", row["rfc"]) \
                                .eq("empresa_id", empresa_id) \
                                .single() \
                                .execute()
                            if resp.data and resp.data.get("email"):
                                ok = enviar_alerta_resend(
                                    resp.data["email"],
                                    resp.data["nombre_completo"],
                                    row["periodo"]
                                )
                                if ok:
                                    enviados += 1
                                else:
                                    errores += 1
                        except:
                            errores += 1
                    st.success(f"✅ {enviados} email(s) enviado(s)")
                    if errores:
                        st.error(f"❌ {errores} error(es)")

            with col_a2:
                if st.button("🔔 Enviar Notificación Push", type="primary"):
                    ok = enviar_notificacion_onesignal(
                        "⚠️ Recibo pendiente de firma",
                        "Tienes un recibo de nómina pendiente. Fírmalo ahora en la app OTESA Nómina."
                    )
                    if ok:
                        st.success("✅ Notificación push enviada")
                    else:
                        st.error("❌ Error al enviar notificación push")
        else:
            st.success("✅ Todos los empleados han firmado sus recibos.")
    else:
        st.info("No hay recibos registrados.")


# ==========================================
# TAB 4 — BITÁCORA
# ==========================================
with tab4:
    st.subheader("Bitácora de envíos")

    try:
        resp = supabase.table("envios_log") \
            .select("created_at, destinatario, tipo, estado, detalle, usuarios(nombre_completo)") \
            .eq("empresa_id", empresa_id) \
            .order("created_at", desc=True) \
            .limit(100) \
            .execute()

        if resp.data:
            df_log = pd.DataFrame(resp.data)
            st.dataframe(df_log, use_container_width=True)
        else:
            st.info("No hay registros en la bitácora.")
    except Exception as e:
        st.error(f"Error cargando bitácora: {e}")


# ==========================================
# TAB 5 — ALTA DE PERSONAL
# ==========================================
with tab5:
    st.subheader("Alta de nuevo personal")
    st.caption("Registra nuevos empleados en el sistema. El email es opcional — el empleado lo captura al registrarse en la app.")

    with st.form("form_alta_personal"):
        col1, col2 = st.columns(2)

        with col1:
            nombre_completo = st.text_input("Nombre completo *", placeholder="JUAN PEREZ GARCIA")
            rfc_nuevo       = st.text_input("RFC *", placeholder="PEGJ800101ABC")
            email_nuevo     = st.text_input("Correo electrónico (opcional)", placeholder="juan@ejemplo.com")
            area_nueva      = st.text_input("Área / Departamento *", placeholder="PRODUCCION")

        with col2:
            curp_nuevo    = st.text_input("CURP", placeholder="PEGJ800101HGRRCN09")
            nss_nuevo     = st.text_input("NSS (IMSS)", placeholder="12345678901")
            puesto_nuevo  = st.text_input("Puesto", placeholder="OPERADOR")
            fecha_ingreso = st.date_input("Fecha de ingreso", value=datetime.now())

        rol_nuevo = st.selectbox("Rol", ["empleado", "supervisor", "admin"])
        es_admin  = rol_nuevo == "admin"

        submitted = st.form_submit_button("👤 Registrar Empleado", type="primary")

        if submitted:
            if not nombre_completo or not rfc_nuevo or not area_nueva:
                st.error("⚠️ Los campos marcados con * son obligatorios.")
            else:
                try:
                    check = supabase.table("usuarios") \
                        .select("id") \
                        .eq("rfc_empleado", rfc_nuevo.upper().strip()) \
                        .eq("empresa_id", empresa_id) \
                        .execute()

                    if check.data:
                        st.error(f"⚠️ El RFC {rfc_nuevo.upper()} ya está registrado.")
                    else:
                        nuevo_usuario = {
                            "empresa_id":      empresa_id,
                            "nombre_completo": nombre_completo.upper().strip(),
                            "rfc_empleado":    rfc_nuevo.upper().strip(),
                            "area":            area_nueva.upper().strip(),
                            "rol":             rol_nuevo,
                            "es_admin":        es_admin,
                            "estado":          "ACTIVO",
                        }
                        if email_nuevo and email_nuevo.strip():
                            nuevo_usuario["email"] = email_nuevo.lower().strip()
                        if curp_nuevo:
                            nuevo_usuario["curp"] = curp_nuevo.upper().strip()
                        if nss_nuevo:
                            nuevo_usuario["nss"] = nss_nuevo.strip()
                        if puesto_nuevo:
                            nuevo_usuario["puesto"] = puesto_nuevo.upper().strip()

                        resp_insert = supabase.table("usuarios").insert(nuevo_usuario).execute()

                        if resp_insert.data:
                            st.success(f"✅ Empleado **{nombre_completo.upper()}** registrado correctamente.")
                            st.info("📱 El empleado podrá registrarse en la app usando su RFC.")
                        else:
                            st.error("❌ Error al registrar el empleado.")
                except Exception as e:
                    st.error(f"Error: {e}")

    st.divider()
    st.subheader("Carga masiva de personal")
    st.caption("Sube un archivo Excel o CSV. El email es opcional — los empleados lo capturan al registrarse en la app.")

    plantilla = pd.DataFrame(columns=[
        "nombre_completo", "rfc_empleado", "email", "area",
        "puesto", "curp", "nss", "rol"
    ])
    csv_plantilla = plantilla.to_csv(index=False).encode("utf-8")
    st.download_button(
        "📥 Descargar plantilla CSV",
        data=csv_plantilla,
        file_name="plantilla_empleados.csv",
        mime="text/csv"
    )

    archivo_masivo = st.file_uploader(
        "Sube el archivo con empleados (CSV o Excel)",
        type=["csv", "xlsx"],
        key="carga_masiva_personal"
    )

    if archivo_masivo:
        try:
            if archivo_masivo.name.endswith(".csv"):
                df_nuevos = pd.read_csv(archivo_masivo, encoding='latin-1')
            else:
                df_nuevos = pd.read_excel(archivo_masivo)

            st.info(f"📄 {len(df_nuevos)} empleado(s) detectados en el archivo")
            st.dataframe(df_nuevos, use_container_width=True)

            if st.button("🚀 Cargar Empleados", type="primary", key="btn_carga_masiva"):
                resultados_masivos = []
                progress = st.progress(0)
                total    = len(df_nuevos)

                for i, fila in df_nuevos.iterrows():
                    rfc    = str(fila.get("rfc_empleado", "")).upper().strip()
                    nombre = str(fila.get("nombre_completo", "")).upper().strip()
                    email  = str(fila.get("email", "")).lower().strip()
                    area   = str(fila.get("area", "")).upper().strip()

                    if not rfc or not nombre or not area:
                        resultados_masivos.append({
                            "Nombre": nombre,
                            "RFC":    rfc,
                            "Estado": "⚠️ Faltan campos obligatorios (nombre, RFC, área)"
                        })
                        progress.progress((i + 1) / total)
                        continue

                    check = supabase.table("usuarios") \
                        .select("id") \
                        .eq("rfc_empleado", rfc) \
                        .eq("empresa_id", empresa_id) \
                        .execute()

                    if check.data:
                        resultados_masivos.append({
                            "Nombre": nombre,
                            "RFC":    rfc,
                            "Estado": "⚠️ RFC ya registrado"
                        })
                        progress.progress((i + 1) / total)
                        continue

                    nuevo = {
                        "empresa_id":      empresa_id,
                        "nombre_completo": nombre,
                        "rfc_empleado":    rfc,
                        "area":            area,
                        "rol":             str(fila.get("rol", "empleado")).lower().strip() or "empleado",
                        "es_admin":        False,
                        "estado":          "ACTIVO",
                    }
                    if email and email != "nan":
                        nuevo["email"] = email
                    if pd.notna(fila.get("curp")) and str(fila.get("curp", "")).strip():
                        nuevo["curp"] = str(fila["curp"]).upper().strip()
                    if pd.notna(fila.get("nss")) and str(fila.get("nss", "")).strip():
                        nuevo["nss"] = str(fila["nss"]).strip()
                    if pd.notna(fila.get("puesto")) and str(fila.get("puesto", "")).strip():
                        nuevo["puesto"] = str(fila["puesto"]).upper().strip()

                    try:
                        supabase.table("usuarios").insert(nuevo).execute()
                        resultados_masivos.append({
                            "Nombre": nombre,
                            "RFC":    rfc,
                            "Estado": "✅ Registrado"
                        })
                    except Exception as e:
                        resultados_masivos.append({
                            "Nombre": nombre,
                            "RFC":    rfc,
                            "Estado": f"❌ Error: {e}"
                        })

                    progress.progress((i + 1) / total)

                st.dataframe(pd.DataFrame(resultados_masivos), use_container_width=True)
                registrados = sum(1 for r in resultados_masivos if "✅" in r["Estado"])
                st.success(f"✅ {registrados} de {total} empleados registrados correctamente.")

        except Exception as e:
            st.error(f"Error leyendo archivo: {e}")

    st.divider()
    st.subheader("Empleados registrados")

    try:
        resp_empleados = supabase.table("usuarios") \
            .select("nombre_completo, rfc_empleado, email, area, rol, estado, auth_user_id") \
            .eq("empresa_id", empresa_id) \
            .order("nombre_completo") \
            .execute()

        if resp_empleados.data:
            df_empleados = pd.DataFrame(resp_empleados.data)
            df_empleados["App"] = df_empleados["auth_user_id"].apply(
                lambda x: "✅ Registrado" if x else "⏳ Pendiente"
            )
            df_empleados = df_empleados.drop(columns=["auth_user_id"])
            st.dataframe(
                df_empleados.rename(columns={
                    "nombre_completo": "Nombre",
                    "rfc_empleado":    "RFC",
                    "email":           "Email",
                    "area":            "Área",
                    "rol":             "Rol",
                    "estado":          "Estado",
                }),
                use_container_width=True
            )
            st.caption(f"Total: {len(df_empleados)} empleados")
        else:
            st.info("No hay empleados registrados.")
    except Exception as e:
        st.error(f"Error cargando empleados: {e}")


# ==========================================
# TAB 6 — ENCUESTAS
# ==========================================
with tab6:
    st.subheader("Resultados de Encuestas")

    try:
        resp_encuestas = supabase.table("publicaciones") \
            .select("id, titulo, contenido, opciones, fecha_limite, activo, created_at, area_destino") \
            .eq("empresa_id", empresa_id) \
            .eq("tipo", "ENCUESTA") \
            .order("created_at", desc=True) \
            .execute()

        if resp_encuestas.data:
            for encuesta in resp_encuestas.data:
                estado_txt = "🟢 Activa" if encuesta.get("activo") else "🔴 Cerrada"
                with st.expander(f"📊 {encuesta['titulo']} — {estado_txt}"):
                    st.caption(encuesta.get("contenido", ""))
                    fecha_lim = encuesta.get("fecha_limite", "")
                    if fecha_lim:
                        st.caption(f"Fecha límite: {fecha_lim[:10]}")

                    resp_votos = supabase.table("votos") \
                        .select("usuario_id, opcion_elegida, area, created_at, usuarios(nombre_completo, rfc_empleado)") \
                        .eq("publicacion_id", encuesta["id"]) \
                        .execute()

                    if resp_votos.data:
                        votos_lista = []
                        for v in resp_votos.data:
                            usuario_data = v.get("usuarios") or {}
                            votos_lista.append({
                                "Voto":       v.get("opcion_elegida", "-"),
                                "Empleado":   usuario_data.get("nombre_completo", "Desconocido"),
                                "RFC":        usuario_data.get("rfc_empleado", "-"),
                                "Área":       v.get("area", "Sin área"),
                                "Fecha Voto": v.get("created_at", "")[:10],
                            })

                        df_votos    = pd.DataFrame(votos_lista)
                        total_votos = len(df_votos)

                        conteo = df_votos["Voto"].value_counts().reset_index()
                        conteo.columns = ["Opción", "Votos"]
                        conteo["Porcentaje"] = (conteo["Votos"] / total_votos * 100).round(1).astype(str) + "%"

                        st.metric("Total de votos", total_votos)

                        col1, col2 = st.columns([2, 1])
                        with col1:
                            st.bar_chart(conteo.set_index("Opción")["Votos"])
                        with col2:
                            st.dataframe(conteo, use_container_width=True, hide_index=True)

                        st.divider()
                        st.markdown("**Votos por Departamento**")
                        df_depto = df_votos.groupby(["Área", "Voto"]).size().reset_index(name="Cantidad")
                        st.dataframe(df_depto, use_container_width=True, hide_index=True)

                        st.divider()
                        st.markdown("**Detalle por Persona**")
                        st.dataframe(
                            df_votos[["Empleado", "RFC", "Área", "Voto", "Fecha Voto"]],
                            use_container_width=True,
                            hide_index=True
                        )

                        st.divider()
                        st.markdown("**📄 Acta en PDF (para el Sindicato)**")
                        st.caption("Incluye la encuesta, totales, la respuesta de cada trabajador, huella digital "
                                   "SHA-256 y espacio de firmas. Si la encuesta sigue abierta, el acta se marca como parcial.")
                        incluir_rfc_pdf = st.checkbox("Incluir el RFC de cada trabajador",
                                                      value=False, key=f"rfc_pdf_{encuesta['id']}")
                        if st.button("📄 Generar acta PDF", key=f"pdf_{encuesta['id']}"):
                            try:
                                q_univ = supabase.table("usuarios").select("id", count="exact") \
                                    .eq("empresa_id", empresa_id).ilike("estado", "ACTIVO")
                                if encuesta.get("area_destino"):
                                    q_univ = q_univ.eq("area", encuesta["area_destino"])
                                universo = q_univ.execute().count
                                pdf_acta = generar_pdf_encuesta(
                                    encuesta, resp_votos.data, nombre_empresa,
                                    universo=universo, incluir_rfc=incluir_rfc_pdf,
                                    generado_por="Portal RRHH"
                                )
                                st.session_state[f"acta_{encuesta['id']}"] = pdf_acta
                            except Exception as e_pdf:
                                st.error(f"No se pudo generar el acta: {e_pdf}")
                        if st.session_state.get(f"acta_{encuesta['id']}"):
                            st.download_button(
                                "⬇️ Descargar acta PDF",
                                data=st.session_state[f"acta_{encuesta['id']}"],
                                file_name=f"Acta_encuesta_{encuesta['id'][:8]}.pdf",
                                mime="application/pdf",
                                key=f"dl_{encuesta['id']}",
                            )
                    else:
                        st.info("Sin votos registrados aún.")
        else:
            st.info("No hay encuestas registradas para esta empresa.")
    except Exception as e:
        st.error(f"Error cargando encuestas: {e}")


# ==========================================
# TAB 7 — MIS DOCUMENTOS
# ==========================================
with tab7:
    st.subheader("Documentos personales de empleados")
    st.caption("Documentos subidos por los empleados desde la app (PDFs e imágenes).")

    try:
        resp_docs = supabase.table("publicaciones") \
            .select("id, titulo, archivo_url, created_at, empleado_id") \
            .eq("empresa_id", empresa_id) \
            .eq("tipo", "DOCUMENTO_PERSONAL") \
            .order("created_at", desc=True) \
            .execute()

        if resp_docs.data:
            empleado_ids = list({doc["empleado_id"] for doc in resp_docs.data if doc.get("empleado_id")})
            resp_usuarios = supabase.table("usuarios") \
                .select("id, nombre_completo, rfc_empleado, area") \
                .in_("id", empleado_ids) \
                .execute()

            usuarios_map = {u["id"]: u for u in (resp_usuarios.data or [])}

            docs_lista = []
            for doc in resp_docs.data:
                usuario_data = usuarios_map.get(doc.get("empleado_id"), {})
                docs_lista.append({
                    "Empleado": usuario_data.get("nombre_completo", "Desconocido"),
                    "RFC":      usuario_data.get("rfc_empleado", "-"),
                    "Área":     usuario_data.get("area", "-"),
                    "Título":   doc.get("titulo", "Sin título"),
                    "Fecha":    doc.get("created_at", "")[:10],
                    "URL":      doc.get("archivo_url", ""),
                })

            df_docs = pd.DataFrame(docs_lista)

            m1, m2 = st.columns(2)
            m1.metric("Total documentos", len(df_docs))
            m2.metric("Empleados con documentos", df_docs["Empleado"].nunique())

            st.divider()

            empleados_lista = ["Todos"] + sorted(df_docs["Empleado"].unique().tolist())
            filtro_empleado = st.selectbox("Filtrar por empleado", empleados_lista)

            if filtro_empleado != "Todos":
                df_docs = df_docs[df_docs["Empleado"] == filtro_empleado]

            for _, row in df_docs.iterrows():
                with st.expander(f"📄 {row['Título']} — {row['Empleado']} ({row['Fecha']})"):
                    col1, col2 = st.columns([2, 1])
                    with col2:
                        st.write(f"**Empleado:** {row['Empleado']}")
                        st.write(f"**RFC:** {row['RFC']}")
                        st.write(f"**Área:** {row['Área']}")
                        st.write(f"**Fecha:** {row['Fecha']}")
                    with col1:
                        url = row["URL"]
                        if url:
                            url_ver = url_firmada_si_privado(url)
                            if es_imagen(url):
                                st.image(url_ver, use_container_width=True)
                            else:
                                st.markdown(f"[📥 Abrir documento]({url_ver})", unsafe_allow_html=True)
                        else:
                            st.warning("Sin archivo adjunto")
        else:
            st.info("No hay documentos personales subidos por los empleados.")
    except Exception as e:
        st.error(f"Error cargando documentos: {e}")


# ==========================================
# TAB 8 — PUBLICACIONES
# ==========================================
with tab8:
    st.subheader("Gestión de Publicaciones")
    st.caption("Crea avisos, encuestas y sube documentos para tus empleados.")

    areas_disponibles = obtener_areas(empresa_id)

    subtab1, subtab2, subtab3, subtab4 = st.tabs([
        "📣 Nuevo Aviso",
        "📋 Nueva Encuesta",
        "📎 Subir Documento",
        "📂 Publicaciones Activas",
    ])

    # ---- SUBTAB 1: NUEVO AVISO ----
    with subtab1:
        st.markdown("### Crear nuevo aviso")
        with st.form("form_nuevo_aviso"):
            titulo_aviso    = st.text_input("Título del aviso *", placeholder="Junta de seguridad el viernes")
            contenido_aviso = st.text_area("Contenido *", placeholder="Estimados colaboradores...", height=150)

            col1, col2 = st.columns(2)
            with col1:
                area_aviso = st.selectbox(
                    "Área destino",
                    ["Todos"] + areas_disponibles,
                    help="Selecciona 'Todos' para que lo vean todos los empleados"
                )
            with col2:
                fecha_limite_aviso = st.date_input(
                    "Fecha límite (opcional)",
                    value=None,
                    help="Deja vacío si no tiene fecha de expiración"
                )

            notif_aviso = st.checkbox("🔔 Enviar notificación push al publicar", value=True)
            submit_aviso = st.form_submit_button("📣 Publicar Aviso", type="primary")

            if submit_aviso:
                if not titulo_aviso or not contenido_aviso:
                    st.error("⚠️ El título y contenido son obligatorios.")
                else:
                    try:
                        nuevo_aviso = {
                            "empresa_id":  empresa_id,
                            "tipo":        "AVISO",
                            "titulo":      titulo_aviso.strip(),
                            "contenido":   contenido_aviso.strip(),
                            "activo":      True,
                            "area_destino": None if area_aviso == "Todos" else area_aviso,
                        }
                        if fecha_limite_aviso:
                            nuevo_aviso["fecha_limite"] = fecha_limite_aviso.isoformat()

                        resp_aviso = supabase.table("publicaciones").insert(nuevo_aviso).execute()

                        if resp_aviso.data:
                            st.success(f"✅ Aviso **{titulo_aviso}** publicado correctamente.")
                            if notif_aviso:
                                ok = enviar_notificacion_onesignal(
                                    f"📣 {titulo_aviso}",
                                    contenido_aviso[:100] + "..." if len(contenido_aviso) > 100 else contenido_aviso
                                )
                                if ok:
                                    st.info("🔔 Notificación push enviada a los empleados.")
                                else:
                                    st.warning("⚠️ Aviso publicado pero no se pudo enviar la notificación push.")
                        else:
                            st.error("❌ Error al publicar el aviso.")
                    except Exception as e:
                        st.error(f"Error: {e}")

    # ---- SUBTAB 2: NUEVA ENCUESTA ----
    with subtab2:
        st.markdown("### Crear nueva encuesta")
        with st.form("form_nueva_encuesta"):
            titulo_enc    = st.text_input("Título de la encuesta *", placeholder="¿Cómo calificarías el comedor?")
            contenido_enc = st.text_area("Descripción / Pregunta *", placeholder="Por favor responde con honestidad...", height=100)

            st.markdown("**Opciones de respuesta** (mínimo 2)")
            op1 = st.text_input("Opción 1 *", placeholder="Excelente")
            op2 = st.text_input("Opción 2 *", placeholder="Bueno")
            op3 = st.text_input("Opción 3 (opcional)", placeholder="Regular")
            op4 = st.text_input("Opción 4 (opcional)", placeholder="Malo")

            col1, col2 = st.columns(2)
            with col1:
                area_enc = st.selectbox(
                    "Área destino",
                    ["Todos"] + areas_disponibles
                )
            with col2:
                fecha_limite_enc = st.date_input("Fecha límite *", value=date.today())

            notif_enc = st.checkbox("🔔 Enviar notificación push al publicar", value=True)
            submit_enc = st.form_submit_button("📋 Publicar Encuesta", type="primary")

            if submit_enc:
                if not titulo_enc or not contenido_enc or not op1 or not op2:
                    st.error("⚠️ Título, descripción y al menos 2 opciones son obligatorios.")
                else:
                    try:
                        opciones = [op for op in [op1, op2, op3, op4] if op.strip()]
                        nueva_enc = {
                            "empresa_id":   empresa_id,
                            "tipo":         "ENCUESTA",
                            "titulo":       titulo_enc.strip(),
                            "contenido":    contenido_enc.strip(),
                            "opciones":     json.dumps(opciones),
                            "activo":       True,
                            "fecha_limite": fecha_limite_enc.isoformat(),
                            "area_destino": None if area_enc == "Todos" else area_enc,
                        }

                        resp_enc = supabase.table("publicaciones").insert(nueva_enc).execute()

                        if resp_enc.data:
                            st.success(f"✅ Encuesta **{titulo_enc}** publicada correctamente.")
                            if notif_enc:
                                ok = enviar_notificacion_onesignal(
                                    f"📋 Nueva encuesta: {titulo_enc}",
                                    "Tu opinión importa. Responde la encuesta en la app OTESA Nómina."
                                )
                                if ok:
                                    st.info("🔔 Notificación push enviada.")
                                else:
                                    st.warning("⚠️ Encuesta publicada pero no se pudo enviar la notificación push.")
                        else:
                            st.error("❌ Error al publicar la encuesta.")
                    except Exception as e:
                        st.error(f"Error: {e}")

    # ---- SUBTAB 3: SUBIR DOCUMENTO ----
    with subtab3:
        st.markdown("### Subir documento para empleados")
        st.caption("Sube PDFs o imágenes como Reglamento Interno, circulares, avisos con firma, etc.")

        with st.form("form_subir_documento"):
            titulo_doc  = st.text_input("Nombre del documento *", placeholder="Reglamento Interno 2026")
            descripcion_doc = st.text_area("Descripción (opcional)", placeholder="Documento actualizado en enero 2026...", height=80)

            col1, col2 = st.columns(2)
            with col1:
                area_doc = st.selectbox("Área destino", ["Todos"] + areas_disponibles)
            with col2:
                plan_doc = st.selectbox("Plan requerido", ["BASICO", "PREMIUM"])

            archivo_doc = st.file_uploader(
                "Selecciona el archivo *",
                type=["pdf", "jpg", "jpeg", "png"],
                help="PDF o imagen"
            )

            notif_doc = st.checkbox("🔔 Enviar notificación push al publicar", value=True)
            submit_doc = st.form_submit_button("📎 Publicar Documento", type="primary")

            if submit_doc:
                if not titulo_doc or not archivo_doc:
                    st.error("⚠️ El título y el archivo son obligatorios.")
                else:
                    try:
                        archivo_bytes = archivo_doc.read()
                        content_type  = archivo_doc.type
                        nombre_unico  = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{archivo_doc.name}"

                        url_doc = subir_archivo_publicaciones(archivo_bytes, nombre_unico, content_type)

                        if url_doc:
                            nuevo_doc = {
                                "empresa_id":    empresa_id,
                                "tipo":          "DOCUMENTO",
                                "titulo":        titulo_doc.strip(),
                                "contenido":     descripcion_doc.strip(),
                                "archivo_url":   url_doc,
                                "activo":        True,
                                "area_destino":  None if area_doc == "Todos" else area_doc,
                                "plan_requerido": plan_doc,
                            }

                            resp_doc = supabase.table("publicaciones").insert(nuevo_doc).execute()

                            if resp_doc.data:
                                st.success(f"✅ Documento **{titulo_doc}** publicado correctamente.")
                                if notif_doc:
                                    ok = enviar_notificacion_onesignal(
                                        f"📎 Nuevo documento: {titulo_doc}",
                                        "Se publicó un nuevo documento en la app OTESA Nómina."
                                    )
                                    if ok:
                                        st.info("🔔 Notificación push enviada.")
                                    else:
                                        st.warning("⚠️ Documento publicado pero no se pudo enviar la notificación.")
                            else:
                                st.error("❌ Error al registrar el documento.")
                        else:
                            st.error("❌ Error al subir el archivo.")
                    except Exception as e:
                        st.error(f"Error: {e}")

    # ---- SUBTAB 4: PUBLICACIONES ACTIVAS ----
    with subtab4:
        st.markdown("### Publicaciones activas")

        if st.button("🔄 Actualizar lista"):
            st.rerun()

        try:
            resp_pubs = supabase.table("publicaciones") \
                .select("id, tipo, titulo, contenido, activo, created_at, area_destino, fecha_limite") \
                .eq("empresa_id", empresa_id) \
                .neq("tipo", "DOCUMENTO_PERSONAL") \
                .order("created_at", desc=True) \
                .execute()

            if resp_pubs.data:
                for pub in resp_pubs.data:
                    tipo      = pub.get("tipo", "")
                    activo    = pub.get("activo", False)
                    emoji     = "📣" if tipo == "AVISO" else "📋" if tipo == "ENCUESTA" else "📎"
                    estado    = "🟢 Activa" if activo else "🔴 Inactiva"
                    area_txt  = pub.get("area_destino") or "Todos"

                    with st.expander(f"{emoji} {pub['titulo']} — {estado} | Área: {area_txt}"):
                        st.caption(f"Tipo: {tipo} | Creada: {pub['created_at'][:10]}")
                        if pub.get("contenido"):
                            st.write(pub["contenido"])
                        if pub.get("fecha_limite"):
                            st.caption(f"Fecha límite: {pub['fecha_limite'][:10]}")

                        col_a, col_b, col_c = st.columns(3)
                        with col_a:
                            nuevo_estado = not activo
                            label = "🔴 Desactivar" if activo else "🟢 Activar"
                            if st.button(label, key=f"toggle_{pub['id']}"):
                                supabase.table("publicaciones").update({"activo": nuevo_estado}).eq("id", pub["id"]).execute()
                                st.rerun()
                        with col_b:
                            if st.button("🔔 Reenviar notif.", key=f"notif_{pub['id']}"):
                                ok = enviar_notificacion_onesignal(
                                    f"{emoji} {pub['titulo']}",
                                    pub.get("contenido", "")[:100]
                                )
                                if ok:
                                    st.success("✅ Notificación reenviada")
                                else:
                                    st.error("❌ Error al reenviar")
                        with col_c:
                            if st.button("🗑️ Eliminar", key=f"del_{pub['id']}"):
                                n_votos = 0
                                if tipo == "ENCUESTA":
                                    n_votos = supabase.table("votos").select("id", count="exact") \
                                        .eq("publicacion_id", pub["id"]).execute().count or 0
                                if n_votos > 0:
                                    # Las respuestas son evidencia: no se borran junto con la encuesta
                                    st.error(f"🔒 Esta encuesta tiene {n_votos} respuesta(s) y no se puede eliminar. "
                                             "Descarga el acta PDF en la pestaña 🗳️ Encuestas y usa 🔴 Desactivar.")
                                else:
                                    # Primero eliminar votos asociados (evita FK constraint)
                                    supabase.table("votos").delete().eq("publicacion_id", pub["id"]).execute()
                                    # Luego eliminar la publicación
                                    supabase.table("publicaciones").delete().eq("id", pub["id"]).execute()
                                    st.rerun()
            else:
                st.info("No hay publicaciones registradas.")
        except Exception as e:
            st.error(f"Error cargando publicaciones: {e}")