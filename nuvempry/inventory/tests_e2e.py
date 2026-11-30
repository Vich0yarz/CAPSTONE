from django.urls import reverse

from accounts.models import Role, User
from accounts.tests_views import Base, CLAVE
from audit.models import Audit
from inventory.models import Item


class FlujoCompletoTests(Base):
    def test_recorrido_completo(self):
        c = self.client
        r = c.post(reverse("register"), {
            "mail_user": "dueno@e2e.cl", "password": CLAVE, "password2": CLAVE,
            "name_user": "Carlos", "surname_user": "Méndez",
            "rut_company": "76.543.210-3", "name_company": "Comercial Andes SpA"})
        self.assertRedirects(r, reverse("home"))
        c.post(reverse("logout"))
        self.assertRedirects(c.post(reverse("login"), {"mail_user": "dueno@e2e.cl", "password": CLAVE}),
                             reverse("home"))

        c.post(reverse("producto_nuevo"), {"name_item": "Cable UTP", "stock": 10})
        p = Item.objects.get()
        c.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 35})   # entrada +25
        c.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 23})   # salida -12
        p.refresh_from_db()
        self.assertEqual(p.stock, 23)
        self.assertEqual(list(Audit.objects.order_by("id_audit").values_list("move_quantity", flat=True)),
                         [10, 25, -12])

        op = Role.objects.get(name_role="Operativo")
        c.post(reverse("administracion"), {"mail_user": "op@e2e.cl", "password": CLAVE, "password2": CLAVE,
                                           "name_user": "Ana", "surname_user": "G", "role": op.pk})
        c.post(reverse("logout"))
        c.post(reverse("login"), {"mail_user": "op@e2e.cl", "password": CLAVE})
        self.assertEqual(c.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 20}).status_code, 200)
        self.assertEqual(c.post(reverse("producto_nuevo"), {"name_item": "Z", "stock": 1}).status_code, 403)
        self.assertEqual(c.get(reverse("administracion")).status_code, 403)
        self.assertEqual(c.get(reverse("auditoria")).status_code, 403)
        self.assertRedirects(c.post(reverse("logout")), reverse("login"))


class MatrizSeguridadTests(Base):
    def setUp(self):
        self.dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        self.emp_b = self.crear("emp@b.cl", "Lector", rut=22222222, dv="2")
        self.item_a = Item.objects.create(company=self.dueno.company, name_item="A", stock=5)
        self.item_b = Item.objects.create(company=self.ajeno.company, name_item="B", stock=5)
        self.audit_b = Audit.objects.create(company=self.ajeno.company, event_type=Audit.PRODUCT_CREATED,
                                            involved="B", user_mail="otro@b.cl")

    def test_acceso_cruzado_bloqueado_100(self):
        self.client.force_login(self.dueno)
        pk = self.item_b.pk
        for nombre in ("producto_detalle", "editar_producto", "eliminar_producto",
                       "subproducto_nuevo", "actualizar_stock"):
            for metodo in ("get", "post"):
                r = getattr(self.client, metodo)(reverse(nombre, args=[pk]), {"stock": 1})
                self.assertIn(r.status_code, (403, 404, 405), f"{metodo} {nombre}")
        self.assertEqual(self.client.get(reverse("auditoria_item_detalle", args=[self.audit_b.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("eliminar_usuario"), {"mail_user": "emp@b.cl"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("cambiar_rol"), {"mail_user": "emp@b.cl", "role": 1}).status_code, 404)
        self.item_b.refresh_from_db()
        self.assertEqual((self.item_b.stock, self.item_b.name_item), (5, "B"))
        self.assertTrue(User.objects.filter(pk="emp@b.cl").exists())

    def test_roles_sin_permiso_bloqueados_en_rutas_de_propietario(self):
        pk = self.item_a.pk
        rutas = [
            ("get", reverse("administracion")), ("post", reverse("administracion")),
            ("post", reverse("eliminar_usuario")), ("post", reverse("cambiar_rol")),
            ("get", reverse("auditoria")),
            ("get", reverse("producto_nuevo")), ("post", reverse("producto_nuevo")),
            ("get", reverse("editar_producto", args=[pk])), ("post", reverse("editar_producto", args=[pk])),
            ("post", reverse("eliminar_producto", args=[pk])), ("post", reverse("subproducto_nuevo", args=[pk])),
        ]
        for rol in ("Operativo", "Lector"):
            self.client.force_login(self.crear(f"{rol.lower()}@a.cl", rol))
            for metodo, url in rutas:
                self.assertEqual(getattr(self.client, metodo)(url).status_code, 403, f"{rol} {metodo} {url}")
            self.assertEqual(self.client.post(reverse("eliminar_cuenta"), {"password": CLAVE}).status_code, 403)
        self.assertEqual(Item.objects.filter(company=self.dueno.company).count(), 1)