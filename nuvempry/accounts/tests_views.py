from django.test import Client, TestCase
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.test import override_settings

from accounts.forms import calcular_dv, parsear_rut
from accounts.models import Company, Role, User
from inventory.models import Item
from inventory import services
from audit.models import Audit

CLAVE = "ClaveSegura123!"


class ClienteFetch(Client):
    """Simula fetch(): los errores llegan como 403/404 en vez de redirigir."""
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("HTTP_SEC_FETCH_MODE", "cors")
        super().__init__(*args, **kwargs)


class Base(TestCase):
    client_class = ClienteFetch

    def crear(self, mail, rol, rut=11111111, dv="1", owner=False):
        empresa, _ = Company.objects.get_or_create(
            rut_company=rut, defaults={"dv": dv, "name_company": f"Empresa {rut}"}
        )
        return User.objects.create_user(
            mail, CLAVE, company=empresa, role=Role.objects.get(name_role=rol),
            name_user="N", surname_user="S", is_owner=owner,
        )


class AccesoTests(Base):
    def test_anonimo_no_entra_a_administracion(self):
        r = self.client.get(reverse("administracion"))
        self.assertRedirects(r, reverse("login"))

    def test_operativo_recibe_403(self):
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        self.assertEqual(self.client.get(reverse("administracion")).status_code, 403)

    def test_logueado_no_entra_a_login_ni_register(self):
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        for nombre in ("login", "register"):
            self.assertRedirects(self.client.get(reverse(nombre)), reverse("home"))

    def test_lista_solo_su_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("emp@a.cl", "Operativo")
        self.crear("otro@b.cl", "Operativo", rut=22222222, dv="2")
        self.client.force_login(dueno)
        r = self.client.get(reverse("administracion"))
        self.assertContains(r, "emp@a.cl")
        self.assertNotContains(r, "otro@b.cl")

    def test_filtro_por_rol(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("emp@a.cl", "Operativo")
        self.crear("lec@a.cl", "Lector")
        self.client.force_login(dueno)
        operativo = Role.objects.get(name_role="Operativo")
        r = self.client.get(reverse("administracion"), {"rol": operativo.pk})
        self.assertContains(r, "emp@a.cl")
        self.assertNotContains(r, "lec@a.cl")

    def test_filtro_invalido_se_ignora(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("emp@a.cl", "Operativo")
        self.client.force_login(dueno)
        r = self.client.get(reverse("administracion"), {"rol": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "emp@a.cl")


class ManipulacionTests(Base):
    def test_operativo_no_puede_eliminar_ni_con_post_manual(self):
        op = self.crear("op@a.cl", "Operativo")
        self.crear("emp@a.cl", "Lector")
        self.client.force_login(op)
        r = self.client.post(reverse("eliminar_usuario"), {"mail_user": "emp@a.cl"})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(User.objects.filter(pk="emp@a.cl").exists())

    def test_no_se_elimina_usuario_de_otra_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("otro@b.cl", "Operativo", rut=22222222, dv="2")
        self.client.force_login(dueno)
        r = self.client.post(reverse("eliminar_usuario"), {"mail_user": "otro@b.cl"})
        self.assertEqual(r.status_code, 404)
        self.assertTrue(User.objects.filter(pk="otro@b.cl").exists())

    def test_no_se_cambia_rol_de_otra_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        ajeno = self.crear("otro@b.cl", "Lector", rut=22222222, dv="2")
        self.client.force_login(dueno)
        propietario = Role.objects.get(name_role="Propietario")
        r = self.client.post(
            reverse("cambiar_rol"), {"mail_user": "otro@b.cl", "role": propietario.pk}
        )
        self.assertEqual(r.status_code, 404)
        ajeno.refresh_from_db()
        self.assertEqual(ajeno.role.name_role, "Lector")

    def test_no_se_elimina_al_dueno(self):
        self.crear("dueno@a.cl", "Propietario", owner=True)
        socio = self.crear("socio@a.cl", "Propietario")
        self.client.force_login(socio)
        self.client.post(reverse("eliminar_usuario"), {"mail_user": "dueno@a.cl"})
        self.assertTrue(User.objects.filter(pk="dueno@a.cl").exists())

    def test_dueno_cambia_rol_de_su_empleado(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        emp = self.crear("emp@a.cl", "Lector")
        self.client.force_login(dueno)
        operativo = Role.objects.get(name_role="Operativo")
        self.client.post(reverse("cambiar_rol"), {"mail_user": "emp@a.cl", "role": operativo.pk})
        emp.refresh_from_db()
        self.assertEqual(emp.role.name_role, "Operativo")


class LoginRegistroTests(Base):
    datos = {
        "mail_user": "nuevo@x.cl", "password": CLAVE, "password2": CLAVE,
        "name_user": "Ana", "surname_user": "Pérez", "rut_company": "12.345.678-5",
        "name_company": "Demo SpA",
    }

    def test_registro_valido_crea_empresa_y_propietario(self):
        r = self.client.post(reverse("register"), self.datos)
        self.assertRedirects(r, reverse("home"))
        u = User.objects.get(pk="nuevo@x.cl")
        self.assertTrue(u.is_owner)
        self.assertEqual(u.role.name_role, "Propietario")
        self.assertEqual((u.company.rut_company, u.company.dv), (12345678, "5"))

    def test_dv_incorrecto_no_crea_nada(self):
        r = self.client.post(reverse("register"), {**self.datos, "rut_company": "12345678-9"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Company.objects.exists())

    def test_login_correcto_e_incorrecto(self):
        self.crear("a@a.cl", "Lector")
        r = self.client.post(reverse("login"), {"mail_user": "a@a.cl", "password": CLAVE})
        self.assertRedirects(r, reverse("home"))
        self.client.post(reverse("logout"))
        r = self.client.post(reverse("login"), {"mail_user": "a@a.cl", "password": "mala"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "incorrectos")

    def test_registro_con_claves_distintas(self):
        r = self.client.post(reverse("register"), {**self.datos, "password2": "otra"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Company.objects.exists())

    def test_error_de_rut_vuelve_al_paso_2(self):
        r = self.client.post(reverse("register"), {**self.datos, "rut_company": "12345678-9"})
        self.assertEqual(r.context["paso_inicial"], 2)

    def test_error_de_correo_vuelve_al_paso_1(self):
        self.crear("nuevo@x.cl", "Lector")
        r = self.client.post(reverse("register"), self.datos)
        self.assertEqual(r.context["paso_inicial"], 1)

    def test_empresa_ya_registrada(self):
        self.crear("otro@x.cl", "Propietario", rut=12345678, dv="5", owner=True)
        r = self.client.post(reverse("register"), self.datos)  # usa el RUT 12.345.678-5
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "ya está registrada")
        self.assertFalse(User.objects.filter(pk="nuevo@x.cl").exists())

    def test_correo_en_mayusculas_se_guarda_en_minusculas(self):
        self.client.post(reverse("register"), {**self.datos, "mail_user": "NUEVO@X.CL"})
        self.assertTrue(User.objects.filter(pk="nuevo@x.cl").exists())

    def test_contrasenas_debiles_se_rechazan(self):
        for clave in ["abc", "12345678", "password"]:
            r = self.client.post(reverse("register"), {**self.datos, "password": clave, "password2": clave})
            self.assertEqual(r.status_code, 200)
        self.assertFalse(Company.objects.exists())

    def test_login_correo_inexistente_mismo_mensaje(self):
        self.crear("existe@a.cl", "Lector")
        r1 = self.client.post(reverse("login"), {"mail_user": "existe@a.cl", "password": "Erronea123"})
        r2 = self.client.post(reverse("login"), {"mail_user": "noexiste@a.cl", "password": "Erronea123"})
        self.assertEqual(r1.context["form"].non_field_errors(), r2.context["form"].non_field_errors())
        self.assertContains(r2, "incorrectos")

    def test_contrasenas_debiles_muestran_error(self):
        for clave in ["Ab1!", "password123", "123456789"]:
            r = self.client.post(reverse("register"), {**self.datos, "password": clave, "password2": clave})
            self.assertEqual(r.status_code, 200, clave)
            self.assertTrue(r.context["form"].errors.get("password"), clave)
            self.assertEqual(r.context["paso_inicial"], 1)
        self.assertFalse(Company.objects.exists())

    def test_rut_con_letras_y_muy_corto(self):
        for rut in ["12.34A.678-5", "1-9"]:
            r = self.client.post(reverse("register"), {**self.datos, "rut_company": rut})
            self.assertEqual(r.context["paso_inicial"], 2, rut)
        self.assertFalse(Company.objects.exists())

    def test_registro_inicia_tour(self):
        self.client.post(reverse("register"), self.datos)
        self.assertTrue(self.client.session.get("iniciar_tour"))

    @override_settings(AXES_FAILURE_LIMIT=5)
    def test_bloqueo_tras_intentos_fallidos(self):
        self.crear("a@a.cl", "Lector")
        for _ in range(5):
            self.client.post(reverse("login"), {"mail_user": "a@a.cl", "password": "mala"})
        r = self.client.post(reverse("login"), {"mail_user": "a@a.cl", "password": CLAVE})
        self.assertNotEqual(r.status_code, 302)
        self.assertEqual(self.client.get(reverse("home")).status_code, 302)


class TrabajadorTests(Base):
    def datos(self, **extra):
        operativo = Role.objects.get(name_role="Operativo")
        base = {
            "mail_user": "Nuevo@A.cl", "password": CLAVE, "password2": CLAVE,
            "name_user": "Luis", "surname_user": "Rojas", "role": operativo.pk,
        }
        base.update(extra)
        return base

    def test_dueno_crea_trabajador_en_su_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.client.force_login(dueno)
        r = self.client.post(reverse("administracion"), self.datos())
        self.assertRedirects(r, reverse("administracion"))
        t = User.objects.get(pk="nuevo@a.cl")  # el correo quedó en minúsculas
        self.assertEqual(t.company, dueno.company)
        self.assertFalse(t.is_owner)
        self.assertEqual(t.role.name_role, "Operativo")
        self.assertTrue(t.password.startswith("argon2$"))

    def test_claves_distintas_no_crea_trabajador(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.client.force_login(dueno)
        r = self.client.post(reverse("administracion"), self.datos(password2="otra"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no coinciden")
        self.assertFalse(User.objects.filter(pk="nuevo@a.cl").exists())

    def test_operativo_no_puede_crear_trabajadores(self):
        op = self.crear("op@a.cl", "Operativo")
        self.client.force_login(op)
        r = self.client.post(reverse("administracion"), self.datos())
        self.assertEqual(r.status_code, 403)
        self.assertFalse(User.objects.filter(pk="nuevo@a.cl").exists())

    def test_no_se_puede_asignar_otra_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("otro@b.cl", "Lector", rut=22222222, dv="2")
        self.client.force_login(dueno)
        self.client.post(
            reverse("administracion"),
            self.datos(company=22222222, rut_company=22222222),
        )
        t = User.objects.get(pk="nuevo@a.cl")
        self.assertEqual(t.company, dueno.company)

    def test_correo_duplicado(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("nuevo@a.cl", "Lector")
        self.client.force_login(dueno)
        r = self.client.post(reverse("administracion"), self.datos())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "ya está registrado")

    def test_error_reabre_la_ventana(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.client.force_login(dueno)
        r = self.client.post(reverse("administracion"), self.datos(password2="otra"))
        self.assertTrue(r.context["abrir_form"])

    def test_lector_no_puede_agregar_ni_eliminar(self):
        self.crear("emp@a.cl", "Operativo")
        self.client.force_login(self.crear("lec@a.cl", "Lector"))
        self.assertEqual(self.client.post(reverse("administracion"), self.datos()).status_code, 403)
        self.assertEqual(self.client.post(reverse("eliminar_usuario"), {"mail_user": "emp@a.cl"}).status_code, 403)
        self.assertFalse(User.objects.filter(pk="nuevo@a.cl").exists())
        self.assertTrue(User.objects.filter(pk="emp@a.cl").exists())

class ConfiguracionTests(Base):
    def test_requiere_sesion(self):
        r = self.client.get(reverse("configuracion"))
        self.assertRedirects(r, reverse("login") + "?next=" + reverse("configuracion"))

    def test_cambiar_datos_ignora_el_correo(self):
        u = self.crear("a@a.cl", "Lector")
        self.client.force_login(u)
        r = self.client.post(reverse("configuracion"), {
            "accion": "datos", "name_user": "Ana María", "surname_user": "Soto Díaz",
            "mail_user": "otro@x.cl",   # intento de cambiar el correo: se ignora
        })
        self.assertRedirects(r, reverse("configuracion"))
        u.refresh_from_db()
        self.assertEqual((u.name_user, u.surname_user), ("Ana María", "Soto Díaz"))
        self.assertTrue(User.objects.filter(pk="a@a.cl").exists())

    def test_cambiar_clave_mantiene_la_sesion(self):
        u = self.crear("a@a.cl", "Lector")
        self.client.force_login(u)
        r = self.client.post(reverse("configuracion"), {
            "accion": "clave", "clave_actual": CLAVE,
            "clave_nueva": "OtraClave456!", "clave_nueva2": "OtraClave456!",
        })
        self.assertRedirects(r, reverse("configuracion"))
        u.refresh_from_db()
        self.assertTrue(u.check_password("OtraClave456!"))
        self.assertEqual(self.client.get(reverse("configuracion")).status_code, 200)

    def test_clave_actual_incorrecta_no_cambia_nada(self):
        u = self.crear("a@a.cl", "Lector")
        self.client.force_login(u)
        r = self.client.post(reverse("configuracion"), {
            "accion": "clave", "clave_actual": "mala",
            "clave_nueva": "OtraClave456!", "clave_nueva2": "OtraClave456!",
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no es correcta")
        u.refresh_from_db()
        self.assertTrue(u.check_password(CLAVE))


class EliminarCuentaTests(Base):
    def test_solo_el_dueno_puede(self):
        self.crear("dueno@a.cl", "Propietario", owner=True)
        op = self.crear("op@a.cl", "Operativo")
        self.client.force_login(op)
        r = self.client.post(reverse("eliminar_cuenta"), {"password": CLAVE})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(Company.objects.filter(rut_company=11111111).exists())

    def test_clave_incorrecta_no_borra(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.client.force_login(dueno)
        r = self.client.post(reverse("eliminar_cuenta"), {"password": "mala"})
        self.assertRedirects(r, reverse("configuracion"))
        self.assertTrue(Company.objects.filter(rut_company=11111111).exists())

    def test_borra_empresa_usuarios_y_datos_solo_de_esa_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("emp@a.cl", "Operativo")
        self.crear("otro@b.cl", "Lector", rut=22222222, dv="2")
        Item.objects.create(company=dueno.company, name_item="Producto", stock=1)
        self.client.force_login(dueno)
        r = self.client.post(reverse("eliminar_cuenta"), {"password": CLAVE})
        self.assertRedirects(r, reverse("login"))
        self.assertFalse(Company.objects.filter(rut_company=11111111).exists())
        self.assertFalse(User.objects.filter(company_id=11111111).exists())
        self.assertFalse(Item.objects.filter(company_id=11111111).exists())
        self.assertTrue(User.objects.filter(pk="otro@b.cl").exists())  # otra empresa intacta


class RutTests(TestCase):
    def test_formatos_validos(self):
        self.assertEqual(parsear_rut("12.345.678-5"), (12345678, "5"))
        self.assertEqual(parsear_rut("12345678-5"), (12345678, "5"))
        self.assertEqual(parsear_rut(" 12.345.678-5 "), (12345678, "5"))

    def test_digito_k_y_cero(self):
        self.assertEqual(calcular_dv(1000005), "K")
        self.assertEqual(parsear_rut("1000005-k"), (1000005, "K"))  # acepta k minúscula
        self.assertEqual(parsear_rut("1000044-0"), (1000044, "0"))

    def test_formatos_invalidos(self):
        for texto in ["abcdefg-1", "12345678", "1234-5", "12345678-A",
                      "123456789-5", "0000001-9", "12345678-9", ""]:
            with self.assertRaises(ValidationError):
                parsear_rut(texto)


class LogoutTests(Base):
    def test_get_no_cierra_sesion(self):
        self.client.force_login(self.crear("a@a.cl", "Lector"))
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

    def test_post_cierra_sesion(self):
        self.client.force_login(self.crear("a@a.cl", "Lector"))
        r = self.client.post(reverse("logout"))
        self.assertRedirects(r, reverse("login"))
        self.assertEqual(self.client.get(reverse("home")).status_code, 302)


class ReglasDeProteccionTests(Base):
    def setUp(self):
        self.dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.socio = self.crear("socio@a.cl", "Propietario")  # Propietario que no es el dueño
        self.emp = self.crear("emp@a.cl", "Operativo")
        self.lector = self.crear("lec@a.cl", "Lector")
        self.operativo = Role.objects.get(name_role="Operativo")

    def test_no_se_cambia_el_rol_del_propietario(self):
        self.client.force_login(self.socio)
        self.client.post(reverse("cambiar_rol"), {"mail_user": "dueno@a.cl", "role": self.operativo.pk})
        self.dueno.refresh_from_db()
        self.assertEqual(self.dueno.role.name_role, "Propietario")

    def test_no_se_cambia_el_propio_rol(self):
        self.client.force_login(self.socio)
        self.client.post(reverse("cambiar_rol"), {"mail_user": "socio@a.cl", "role": self.operativo.pk})
        self.socio.refresh_from_db()
        self.assertEqual(self.socio.role.name_role, "Propietario")

    def test_propietario_elimina_a_un_trabajador(self):
        self.client.force_login(self.dueno)
        r = self.client.post(reverse("eliminar_usuario"), {"mail_user": "emp@a.cl"})
        self.assertRedirects(r, reverse("administracion"))
        self.assertFalse(User.objects.filter(pk="emp@a.cl").exists())

    def test_no_se_elimina_a_si_mismo(self):
        self.client.force_login(self.socio)
        self.client.post(reverse("eliminar_usuario"), {"mail_user": "socio@a.cl"})
        self.assertTrue(User.objects.filter(pk="socio@a.cl").exists())

    def test_operativo_y_lector_no_pueden_cambiar_roles(self):
        for usuario in (self.emp, self.lector):
            self.client.force_login(usuario)
            r = self.client.post(reverse("cambiar_rol"), {"mail_user": "lec@a.cl", "role": self.operativo.pk})
            self.assertEqual(r.status_code, 403)


class CsrfTests(Base):
    def test_post_sin_token_es_rechazado_en_todas_las_rutas_sensibles(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.crear("emp@a.cl", "Operativo")
        item = Item.objects.create(company=dueno.company, name_item="X", stock=5)

        anonimo = Client(enforce_csrf_checks=True)
        for nombre in ("login", "register"):
            self.assertEqual(anonimo.post(reverse(nombre), {}).status_code, 403, nombre)

        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(dueno)
        casos = [
            (reverse("administracion"), {"mail_user": "x@a.cl"}),
            (reverse("eliminar_usuario"), {"mail_user": "emp@a.cl"}),
            (reverse("cambiar_rol"), {"mail_user": "emp@a.cl", "role": 1}),
            (reverse("configuracion"), {"accion": "datos", "name_user": "Z", "surname_user": "Z"}),
            (reverse("eliminar_cuenta"), {"password": CLAVE}),
            (reverse("producto_nuevo"), {"name_item": "Y", "stock": 1}),
            (reverse("actualizar_stock", args=[item.pk]), {"stock": 9}),
            (reverse("eliminar_producto", args=[item.pk]), {}),
            (reverse("logout"), {}),
        ]
        for url, datos in casos:
            self.assertEqual(cliente.post(url, datos).status_code, 403, url)

        self.assertTrue(User.objects.filter(pk="emp@a.cl").exists())
        item.refresh_from_db()
        self.assertEqual(item.stock, 5)


class TourTests(Base):
    def test_desactivar_tour(self):
        self.client.force_login(self.crear("dueno@a.cl", "Propietario", owner=True))
        s = self.client.session; s["iniciar_tour"] = True; s.save()
        self.assertEqual(self.client.get(reverse("desactivar_tour")).status_code, 405)
        r = self.client.post(reverse("desactivar_tour"))
        self.assertEqual(r.json(), {"ok": True})
        self.assertNotIn("iniciar_tour", self.client.session)

    def test_context_processor_segun_rol(self):
        self.client.force_login(self.crear("dueno@a.cl", "Propietario", owner=True))
        self.assertIn("tour_pasos", self.client.get(reverse("home")).context)
        self.client.force_login(self.crear("lec@a.cl", "Lector"))
        self.assertNotIn("tour_pasos", self.client.get(reverse("home")).context)


class HomeTests(Base):
    def test_requiere_sesion(self):
        self.assertEqual(self.client.get(reverse("home")).status_code, 302)

    def test_dashboard_vacio_responde(self):
        self.client.force_login(self.crear("dueno@a.cl", "Propietario", owner=True))
        r = self.client.get(reverse("home"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["por_reponer"], [])

    def test_por_reponer_agotado_y_stock_bajo_solo_de_su_empresa(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        Item.objects.create(company=dueno.company, name_item="Agotado", stock=0)
        Item.objects.create(company=dueno.company, name_item="Poco", stock=2)
        Item.objects.create(company=dueno.company, name_item="Lleno", stock=50)
        Item.objects.create(company=ajeno.company, name_item="Ajeno", stock=0)
        self.client.force_login(dueno)
        reponer = {p["nombre"]: p["estado"] for p in self.client.get(reverse("home")).context["por_reponer"]}
        self.assertEqual(reponer, {"Agotado": "Agotado", "Poco": "Stock bajo"})


class RedireccionErroresTests(Base):
    NAV = {"HTTP_SEC_FETCH_MODE": "navigate"}

    def test_sin_permiso_va_al_home(self):
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        r = self.client.get(reverse("administracion"), **self.NAV)
        self.assertRedirects(r, reverse("home"))

    @override_settings(DEBUG=False)
    def test_url_inexistente_logeado_va_al_home(self):
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        self.assertRedirects(self.client.get("/no-existe/", **self.NAV), reverse("home"))

    @override_settings(DEBUG=False)
    def test_url_inexistente_anonimo_va_al_login(self):
        self.assertRedirects(self.client.get("/no-existe/", **self.NAV), reverse("login"))

    def test_fetch_sigue_recibiendo_403(self):
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        r = self.client.get(reverse("administracion"), HTTP_SEC_FETCH_MODE="cors")
        self.assertEqual(r.status_code, 403)


class DashboardCategoriaTests(Base):
    def test_ventas_previas_conservan_categoria_al_crear_subproducto(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        p = Item.objects.create(company=dueno.company, name_item="Camisa",
                                category="Ropa", price=1000, stock=10)
        services.actualizar_stock(dueno, p.pk, 7)                     # venta de 3 como producto simple
        services.crear_subproducto(dueno, p, "CAM-0001", 5, "Talla M")  # pasa a ser carpeta
        self.client.force_login(dueno)
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual([s["categoria"] for s in series], ["Ropa"])
        self.assertEqual(sum(series[0]["ingresos"]), 3000)

    def test_nombre_largo_conserva_categoria(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        p = Item.objects.create(company=dueno.company, name_item="Pantalón de gabardina azul",
                                category="Ropa", price=500, stock=10)
        services.actualizar_stock(dueno, p.pk, 8)
        self.client.force_login(dueno)
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual([s["categoria"] for s in series], ["Ropa"])

    def test_renombrado_conserva_categoria_y_precio_historico(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        p = Item.objects.create(company=dueno.company, name_item="Camisa",
                                category="Ropa", price=1000, stock=10)
        services.actualizar_stock(dueno, p.pk, 7)          # venta de 3 a $1000
        services.editar_producto(dueno, p, {"name_item": "Polera", "category": "Verano", "price": 2000})
        self.client.force_login(dueno)
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual([s["categoria"] for s in series], ["Ropa"])
        self.assertEqual(sum(series[0]["ingresos"]), 3000)

    def test_evento_guarda_copia(self):
        dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        p = Item.objects.create(company=dueno.company, name_item="X", category="Ropa", price=500, stock=5)
        services.actualizar_stock(dueno, p.pk, 2)
        a = Audit.objects.get()
        self.assertEqual((a.item_id, a.category, a.unit_price), (p.pk, "Ropa", 500))