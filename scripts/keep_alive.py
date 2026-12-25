"""Mantiene despierta la app de Streamlit Community Cloud.

Abre la app en un navegador real (una petición HTTP simple no cuenta como
tráfico). Si la app está dormida, presiona el botón de despertar y espera a que
cargue. Sale con código 1 si no logra ver la app, para que GitHub avise del fallo.
"""
import os
import sys
import time

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

URL = os.environ.get(
    "APP_URL", "https://otesa-app-rrhh-ojgssfmvavqwddbdtkt7ut.streamlit.app/"
)
BOTON_DESPERTAR = "Yes, get this app back up!"
TEXTO_APP = "Portal de Recursos Humanos"   # título que muestra la app al cargar
ESPERA_DESPERTAR_MS = 240_000              # hasta 4 min para despertar
PERMANENCIA_S = 45                         # tiempo conectado para contar como visita


def app_visible(page) -> bool:
    """Busca el título de la app en la página y en todos sus iframes.

    Streamlit Cloud muestra la app dentro de un iframe, y get_by_text sobre la
    página principal no entra a los iframes.
    """
    for fr in page.frames:
        try:
            if fr.get_by_text(TEXTO_APP, exact=False).first.is_visible():
                return True
        except Exception:
            continue
    return False


def diagnostico(page) -> None:
    print(f"DIAGNÓSTICO url={page.url!r} título={page.title()!r}", flush=True)
    for i, fr in enumerate(page.frames):
        try:
            texto = fr.locator("body").inner_text(timeout=3000)[:400].replace("\n", " | ")
        except Exception as e:  # noqa: BLE001
            texto = f"(no se pudo leer: {type(e).__name__})"
        print(f"  frame {i} url={fr.url!r} texto={texto!r}", flush=True)


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        try:
            page.goto(URL, wait_until="domcontentloaded", timeout=90_000)

            # ¿Está dormida? El botón aparece unos segundos después de cargar.
            boton = page.get_by_role("button", name=BOTON_DESPERTAR)
            try:
                boton.wait_for(state="visible", timeout=15_000)
                print("App dormida: presionando el botón de despertar.", flush=True)
                boton.click()
            except PWTimeout:
                print("No apareció el botón de despertar (la app ya estaba despierta).", flush=True)

            # La app debe mostrar su título; así confirmamos que corre de verdad.
            limite = time.time() + ESPERA_DESPERTAR_MS / 1000
            while time.time() < limite:
                if app_visible(page):
                    print(f"App activa. Permanezco {PERMANENCIA_S} s conectado.", flush=True)
                    time.sleep(PERMANENCIA_S)
                    return 0
                time.sleep(3)
            print("ERROR: la app no mostró su contenido a tiempo.", file=sys.stderr, flush=True)
            diagnostico(page)
            page.screenshot(path="keep_alive_error.png", full_page=True)
            return 1
        except PWTimeout:
            print("ERROR: la app no mostró su contenido a tiempo.", file=sys.stderr)
            try:
                page.screenshot(path="keep_alive_error.png", full_page=True)
            except Exception:
                pass
            return 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
