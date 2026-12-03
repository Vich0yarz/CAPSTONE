"""
E2E-02 · Recorrido completo por HTTP real contra un servidor Nuvempry encendido.

Usa requests.Session(): cookies, token CSRF y redirecciones reales (fuera del cliente de Django).

Uso (desde la carpeta nuvempry, con el servidor encendido en otra consola):
    python scripts/e2e_http.py                                  # http://127.0.0.1:8000
    python scripts/e2e_http.py https://mi-app.onrender.com      # contra Render
    python scripts/e2e_http.py --conservar                      # no borra la empresa de prueba

Código de salida: 0 = todo OK · 1 = algún paso falló · 2 = no se pudo conectar.
"""
import argparse
import random
import re
import string
import sys
import time
from urllib.parse import urljoin, urlparse

import requests

CLAVE = "SeguraE2E2026!"
TIMEOUT = 90  # segundos (Render Free puede tardar en despertar)


# ---------------------------------------------------------------- utilidades
def dv_rut(numero):
    """Dígito verificador chileno (módulo 11)."""
    suma, mult = 0, 2
    for d in reversed(str(numero)):
        suma += int(d) * mult
        mult = 2 if mult == 7 else mult + 1
    resto = 11 - suma % 11
    return "0" if resto == 11 else "K" if resto == 10 else str(resto)


def rut_aleatorio():
    n = random.randint(60_000_000, 79_999_999)
    return f"{n:,}".replace(",", ".") + "-" + dv_rut(n)


def sufijo():
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=6))


def ruta(respuesta):
    """Ruta a la que redirige una respuesta 3xx (ej: '/login/')."""
    return urlparse(respuesta.headers.get("Location", "")).path


def errores_html(html):
    """Extrae mensajes de error de un formulario para mostrarlos si algo falla."""
    textos = re.findall(r'class="nv-error[^"]*">\s*([^<]+?)\s*<', html)
    textos += re.findall(r'alert-danger[^>]*>\s*([^<]+?)\s*<', html)
    return " | ".join(textos)[:300]


def json_seguro(respuesta):
    try:
        return respuesta.json()
    except ValueError:
        return {}


class Abortar(Exception):
    pass


# ---------------------------------------------------------------- cliente
class Recorrido:
    def __init__(self, base):
        self.base = base.rstrip("/") + "/"
        self.s = requests.Session()
        # "cors" = se comporta como fetch: los errores llegan como 403/404 en vez de redirigir al inicio
        self.s.headers.update({"User-Agent": "nuvempry-e2e/1.0", "Sec-Fetch-Mode": "cors"})
        self.paso = 0
        self.fallos = 0

    def url(self, r):
        return urljoin(self.base, r.lstrip("/"))

    def get(self, r, **kw):
        return self.s.get(self.url(r), allow_redirects=False, timeout=TIMEOUT, **kw)

    def post(self, r, datos=None, headers=None):
        token = self.s.cookies.get("csrftoken")
        if not token:
            raise Abortar(f"No hay cookie csrftoken antes de POST {r} (falta un GET previo)")
        datos = dict(datos or {})
        datos["csrfmiddlewaretoken"] = token
        cabeceras = {"Referer": self.url(r), "X-CSRFToken": token}  # Referer: exigido por Django en HTTPS
        cabeceras.update(headers or {})
        return self.s.post(self.url(r), data=datos, headers=cabeceras,
                           allow_redirects=False, timeout=TIMEOUT)

    def verificar(self, descripcion, condicion, detalle="", obligatorio=False):
        self.paso += 1
        marca = "OK   " if condicion else "FALLA"
        print(f"[{self.paso:02d}] {marca} {descripcion}" + (f"  ·  {detalle}" if detalle else ""))
        if not condicion:
            self.fallos += 1
            if obligatorio:
                raise Abortar(descripcion)
        return condicion

    # acciones reutilizadas
    def login(self, correo, clave):
        self.get("/login/")
        r = self.post("/login/", {"mail_user": correo, "password": clave})
        return r

    def logout(self):
        return self.post("/logout/")


# ---------------------------------------------------------------- recorrido
def ejecutar(base, conservar):
    e2e = Recorrido(base)
    s = sufijo()
    dueno = f"dueno.{s}@e2e.cl"
    operativo = f"operativo.{s}@e2e.cl"
    producto = f"Cable E2E {s}"
    rut = rut_aleatorio()
    print(f"Servidor: {e2e.base}\nEmpresa: E2E {s}  ·  RUT {rut}  ·  Propietario {dueno}\n")

    # 0. Primera carga (arranque en frío si el servidor estaba dormido)
    t0 = time.perf_counter()
    r = e2e.get("/login/")
    e2e.verificar("Primera carga de /login/", r.status_code == 200,
                  f"HTTP {r.status_code} en {time.perf_counter() - t0:.2f} s", obligatorio=True)

    # 1. Registro de empresa + Propietario (login automático)
    e2e.get("/register/")
    r = e2e.post("/register/", {
        "name_user": "Carlos", "surname_user": "Méndez", "mail_user": dueno,
        "password": CLAVE, "password2": CLAVE,
        "rut_company": rut, "name_company": f"E2E {s} SpA",
    })
    e2e.verificar("Registro crea empresa y redirige al inicio", r.status_code == 302 and ruta(r) == "/",
                  f"HTTP {r.status_code} → {ruta(r) or errores_html(r.text)}", obligatorio=True)
    r = e2e.get("/")
    e2e.verificar("Sesión iniciada automáticamente tras registrar", r.status_code == 200, f"HTTP {r.status_code}")

    # 2. Logout y login
    r = e2e.logout()
    e2e.verificar("Logout por POST redirige a /login/", r.status_code == 302 and ruta(r) == "/login/",
                  f"HTTP {r.status_code} → {ruta(r)}")
    r = e2e.get("/")
    e2e.verificar("Sin sesión, el inicio redirige a /login/", r.status_code == 302 and ruta(r) == "/login/",
                  f"HTTP {r.status_code} → {ruta(r)}")
    r = e2e.login(dueno, CLAVE)
    e2e.verificar("Login del Propietario", r.status_code == 302 and ruta(r) == "/",
                  f"HTTP {r.status_code} → {ruta(r) or errores_html(r.text)}", obligatorio=True)

    # 3. Crear producto
    e2e.get("/inventario/")
    r = e2e.post("/inventario/nuevo/", {"name_item": producto, "stock": 10,
                                        "category": "E2E", "price": 1000})
    e2e.verificar("Crear producto (stock 10)", json_seguro(r).get("ok") is True,
                  f"HTTP {r.status_code} {errores_html(r.text) if not json_seguro(r) else ''}", obligatorio=True)
    r = e2e.get("/inventario/", params={"q": producto})
    ids = re.findall(r'data-item-id="(\d+)"', r.text)
    e2e.verificar("El producto aparece en el listado", len(ids) == 1, f"ids={ids}", obligatorio=True)
    pk = ids[0]

    # 4. Entrada y salida de stock
    r = e2e.post(f"/inventario/{pk}/stock/", {"stock": 35})
    d = json_seguro(r)
    e2e.verificar("Entrada: 10 → 35", r.status_code == 200 and d.get("stock") == 35, f"HTTP {r.status_code} {d}")
    r = e2e.post(f"/inventario/{pk}/stock/", {"stock": 23})
    d = json_seguro(r)
    e2e.verificar("Salida: 35 → 23", r.status_code == 200 and d.get("stock") == 23, f"HTTP {r.status_code} {d}")

    # 5. Auditoría
    r = e2e.get("/auditoria/", params={"q": producto})
    e2e.verificar("Auditoría registra la entrada (10 → 35)", "10 → 35" in r.text, f"HTTP {r.status_code}")
    e2e.verificar("Auditoría registra la salida (35 → 23)", "35 → 23" in r.text, f"HTTP {r.status_code}")

    # 6. Agregar un Operativo
    r = e2e.get("/administracion/")
    rol = re.search(r'<option value="(\d+)"[^>]*>\s*Operativo\s*</option>', r.text)
    e2e.verificar("Rol Operativo disponible en el formulario", rol is not None, obligatorio=True)
    r = e2e.post("/administracion/", {
        "name_user": "Ana", "surname_user": "Gómez", "mail_user": operativo,
        "password": CLAVE, "password2": CLAVE, "role": rol.group(1),
    })
    e2e.verificar("Agregar Operativo", r.status_code == 302 and ruta(r) == "/administracion/",
                  f"HTTP {r.status_code} → {ruta(r) or errores_html(r.text)}", obligatorio=True)
    e2e.logout()

    # 7. Permisos del Operativo
    r = e2e.login(operativo, CLAVE)
    e2e.verificar("Login del Operativo", r.status_code == 302 and ruta(r) == "/",
                  f"HTTP {r.status_code} → {ruta(r)}", obligatorio=True)
    r = e2e.get("/inventario/")  # renueva el token CSRF tras el login
    r = e2e.post(f"/inventario/{pk}/stock/", {"stock": 20})
    d = json_seguro(r)
    e2e.verificar("Operativo SÍ puede mover stock (23 → 20)",
                  r.status_code == 200 and d.get("stock") == 20, f"HTTP {r.status_code} {d}")
    r = e2e.post("/inventario/nuevo/", {"name_item": "No debería", "stock": 1})
    e2e.verificar("Operativo NO puede crear productos (403)", r.status_code == 403, f"HTTP {r.status_code}")
    for url in ("/administracion/", "/auditoria/"):
        r = e2e.get(url)
        e2e.verificar(f"Operativo NO accede a {url} (403)", r.status_code == 403, f"HTTP {r.status_code}")
    r = e2e.get("/administracion/", headers={"Sec-Fetch-Mode": "navigate"})
    e2e.verificar("Desde el navegador, sin permiso redirige al inicio",
                  r.status_code == 302 and ruta(r) == "/", f"HTTP {r.status_code} → {ruta(r)}")
    r = e2e.logout()
    e2e.verificar("Logout del Operativo", r.status_code == 302 and ruta(r) == "/login/",
                  f"HTTP {r.status_code} → {ruta(r)}")

    # 8. Limpieza: borra la empresa de prueba (usuarios, productos y auditoría)
    if conservar:
        print(f"\n--conservar: la empresa E2E {s} queda en la base de datos (Propietario {dueno} / {CLAVE}).")
    else:
        e2e.login(dueno, CLAVE)
        e2e.get("/configuracion/")
        r = e2e.post("/configuracion/eliminar/", {"password": CLAVE})
        e2e.verificar("Limpieza: empresa de prueba eliminada",
                      r.status_code == 302 and ruta(r) == "/login/", f"HTTP {r.status_code} → {ruta(r)}")
        r = e2e.get("/")
        e2e.verificar("Tras eliminar, la sesión quedó cerrada",
                      r.status_code == 302 and ruta(r) == "/login/", f"HTTP {r.status_code} → {ruta(r)}")
    return e2e


def main():
    p = argparse.ArgumentParser(description="E2E-02: recorrido por HTTP real contra Nuvempry")
    p.add_argument("base", nargs="?", default="http://127.0.0.1:8000", help="URL del servidor")
    p.add_argument("--conservar", action="store_true", help="no eliminar la empresa de prueba al final")
    args = p.parse_args()

    inicio = time.perf_counter()
    e2e = None
    try:
        e2e = ejecutar(args.base, args.conservar)
    except requests.ConnectionError:
        print(f"\nNo se pudo conectar a {args.base}. ¿Está encendido el servidor (python manage.py runserver)?")
        sys.exit(2)
    except Abortar as err:
        print(f"\nRecorrido detenido: falló un paso obligatorio ({err}).")
        print("Si quedó una empresa de prueba creada, elimínala desde Configuración.")
    total = time.perf_counter() - inicio

    if e2e is None:
        sys.exit(1)
    print(f"\nResultado: {e2e.paso - e2e.fallos}/{e2e.paso} pasos OK · {total:.2f} s")
    sys.exit(0 if e2e.fallos == 0 else 1)


if __name__ == "__main__":
    main()