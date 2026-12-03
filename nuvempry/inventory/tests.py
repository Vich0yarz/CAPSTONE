from django.urls import reverse
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from accounts.tests_views import Base
from audit.models import Audit
from unittest import mock
from unittest import skipUnless
from .models import Item

import threading


def es_json(r):
    return "application/json" in r["Content-Type"]


class InventarioBase(Base):
    def setUp(self):
        self.dueno = self.crear("dueno@a.cl", "Propietario", owner=True)
        self.empresa = self.dueno.company
        self.client.force_login(self.dueno)

    def producto(self, nombre="Camisa", stock=10, empresa=None, **extra):
        return Item.objects.create(
            company=empresa or self.empresa, name_item=nombre, stock=stock, **extra
        )

    def sub(self, padre, sku="CAM-0001", stock=3, **extra):
        if not padre.is_group:  # igual que services.crear_subproducto
            padre.is_group = True
            padre.save(update_fields=["is_group"])
        return Item.objects.create(
            company=padre.company, parent=padre, name_item=padre.name_item,
            category=padre.category, price=padre.price, stock=stock, code_sku=sku, 
        )


class PaginaTests(InventarioBase):
    def nombres(self, **params):
        r = self.client.get(reverse("inventario"), params)
        return [p.name_item for p in r.context["productos"]]

    def test_tarjetas_de_productos_sin_sku_ni_subproductos(self):
        padre = self.producto("Camisa", category="Ropa", price=7990)
        self.sub(padre)
        r = self.client.get(reverse("inventario"))
        self.assertContains(r, "Camisa")
        self.assertContains(r, "Nuevo producto")
        self.assertNotContains(r, "nv-card-sku")  # los productos normales no muestran SKU
        self.assertEqual(len(r.context["productos"]), 1)  # el subproducto no es una tarjeta aparte

    def test_lector_no_ve_el_boton_agregar(self):
        self.producto()
        self.client.force_login(self.crear("lector@a.cl", "Lector"))
        self.assertNotContains(self.client.get(reverse("inventario")), "Nuevo producto")

    def test_busqueda_por_nombre(self):
        self.producto("Camisa")
        self.producto("Pantalón")
        self.assertEqual(self.nombres(q="cam"), ["Camisa"])
        self.assertEqual(self.nombres(q="CAM"), ["Camisa"])
        r = self.client.get(reverse("inventario"), {"q": "xyz"})
        self.assertContains(r, "No hay productos que coincidan")

    def test_ordenes(self):
        self.producto("banana", stock=5, category="Fruta", price=300)
        self.producto("Zapato", stock=1, category="Calzado", price=None)
        self.producto("Cereal", stock=9, category=None, price=100)
        self.assertEqual(self.nombres(), ["banana", "Cereal", "Zapato"])  # sin distinguir mayúsculas
        self.assertEqual(self.nombres(orden="nombre", dir="desc"), ["Zapato", "Cereal", "banana"])
        self.assertEqual(self.nombres(orden="categoria"), ["Zapato", "banana", "Cereal"])  # sin categoría al final
        self.assertEqual(self.nombres(orden="unidades", dir="desc"), ["Cereal", "banana", "Zapato"])
        self.assertEqual(self.nombres(orden="precio"), ["Cereal", "banana", "Zapato"])  # sin precio al final
        self.assertEqual(self.nombres(orden="precio", dir="desc"), ["banana", "Cereal", "Zapato"])

    def test_parametros_de_orden_invalidos_se_ignoran(self):
        self.producto("Camisa")
        r = self.client.get(reverse("inventario"), {"orden": "hack", "dir": "lado"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.nombres(orden="hack"), ["Camisa"])


class CrearProductoTests(InventarioBase):
    def test_crea_con_datos_obligatorios_y_audita(self):
        r = self.client.post(reverse("producto_nuevo"), {"name_item": "Camisa", "stock": 10})
        self.assertEqual(r.json(), {"ok": True, "ver": None})
        p = Item.objects.get(name_item="Camisa")
        self.assertEqual((p.company, p.stock, p.category, p.detail, p.price),
                         (self.empresa, 10, None, None, None))
        a = Audit.objects.get()
        self.assertEqual(a.event_type, Audit.PRODUCT_CREATED)
        self.assertEqual((a.move_quantity, a.past_count, a.user_mail, a.company),
                         (10, 0, "dueno@a.cl", self.empresa))

    def test_crea_con_opcionales_y_precio(self):
        self.client.post(reverse("producto_nuevo"), {
            "name_item": "Polera", "stock": 5, "category": "Ropa",
            "detail": "Algodón", "price": 7990,
        })
        p = Item.objects.get(name_item="Polera")
        self.assertEqual((p.category, p.detail, p.price), ("Ropa", "Algodón", 7990))

    def test_rechaza_datos_invalidos(self):
        invalidos = [
            {"name_item": "X", "stock": -1},
            {"name_item": "X", "stock": 10000},
            {"name_item": "X", "stock": 1, "price": -5},
            {"name_item": "X", "stock": 1, "price": "abc"},
            {"name_item": "X", "stock": 1, "price": "10.5"},
            {"name_item": "X", "stock": 1, "price": 3_000_000_000},
            {"name_item": "", "stock": 1},
            {"name_item": "X"},
        ]
        for datos in invalidos:
            r = self.client.post(reverse("producto_nuevo"), datos)
            self.assertEqual(r.status_code, 200, datos)
            self.assertFalse(es_json(r), datos)
        self.assertFalse(Item.objects.exists())
        self.assertFalse(Audit.objects.exists())

    def test_si_falla_la_auditoria_no_se_crea_el_producto(self):
        with mock.patch("inventory.services._registrar", side_effect=RuntimeError("fallo")):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("producto_nuevo"), {"name_item": "X", "stock": 1})
        self.assertFalse(Item.objects.exists())

    def test_stock_texto_rechazado(self):
        r = self.client.post(reverse("producto_nuevo"), {"name_item": "X", "stock": "abc"})
        self.assertFalse(es_json(r))
        self.assertFalse(Item.objects.exists())

    def test_longitud_255_acepta_256_rechaza(self):
        ok = ("Áñ#ü" * 64)[:255]
        self.assertTrue(self.client.post(reverse("producto_nuevo"), {"name_item": ok, "stock": 1}).json()["ok"])
        r = self.client.post(reverse("producto_nuevo"), {"name_item": "A" * 256, "stock": 1})
        self.assertFalse(es_json(r))
        self.assertEqual(Item.objects.count(), 1)

    def test_xss_se_escapa(self):
        payload = '<script>alert("XSS")</script>'
        self.client.post(reverse("producto_nuevo"),
                         {"name_item": payload, "detail": "<img src=x onerror=alert(1)>", "stock": 1})
        p = Item.objects.get()
        for url in (reverse("inventario"), reverse("producto_detalle", args=[p.pk]), reverse("auditoria")):
            r = self.client.get(url)
            self.assertNotContains(r, "<script>alert", msg_prefix=url)
            self.assertNotContains(r, "<img src=x", msg_prefix=url)
        self.assertContains(self.client.get(reverse("inventario")), "&lt;script&gt;")


class RestriccionesBDTests(InventarioBase):
    def test_check_stock_no_negativo(self):
        p = self.producto(stock=5)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Item.objects.filter(pk=p.pk).update(stock=-2)
        p.refresh_from_db()
        self.assertEqual(p.stock, 5)


class PermisosTests(InventarioBase):
    def test_sin_sesion_va_al_login(self):
        self.client.logout()
        r = self.client.get(reverse("inventario"))
        self.assertRedirects(r, reverse("login") + "?next=" + reverse("inventario"))

    def test_operativo_y_lector_consultan_pero_no_modifican(self):
        p = self.producto()
        for rol in ("Operativo", "Lector"):
            self.client.force_login(self.crear(f"{rol.lower()}@a.cl", rol))
            self.assertEqual(self.client.get(reverse("inventario")).status_code, 200)
            self.assertEqual(self.client.get(reverse("producto_detalle", args=[p.pk])).status_code, 200)
            r = self.client.post(reverse("producto_nuevo"), {"name_item": "Z", "stock": 1})
            self.assertEqual(r.status_code, 403)
            self.assertEqual(self.client.get(reverse("editar_producto", args=[p.pk])).status_code, 403)
            self.assertEqual(self.client.post(reverse("eliminar_producto", args=[p.pk])).status_code, 403)
            self.assertEqual(self.client.get(reverse("subproducto_nuevo", args=[p.pk])).status_code, 403)
        self.assertEqual(Item.objects.count(), 1)
        self.assertFalse(Audit.objects.exists())

    def test_lector_ve_el_detalle_sin_botones_de_edicion(self):
        p = self.producto()
        self.client.force_login(self.crear("lector@a.cl", "Lector"))
        r = self.client.get(reverse("producto_detalle", args=[p.pk]))
        self.assertNotContains(r, reverse("editar_producto", args=[p.pk]))
        self.assertNotContains(r, reverse("eliminar_producto", args=[p.pk]))


class AislamientoTests(InventarioBase):
    def test_listado_y_acceso_cruzado(self):
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        ajeno_item = self.producto("Secreto", empresa=ajeno.company)
        self.assertNotContains(self.client.get(reverse("inventario")), "Secreto")
        for nombre in ("producto_detalle", "editar_producto", "eliminar_producto", "subproducto_nuevo"):
            self.assertEqual(self.client.get(reverse(nombre, args=[ajeno_item.pk])).status_code, 404, nombre)
        self.assertEqual(self.client.post(reverse("eliminar_producto", args=[ajeno_item.pk])).status_code, 404)
        self.assertTrue(Item.objects.filter(pk=ajeno_item.pk).exists())


class DetalleTests(InventarioBase):
    def test_detalle_muestra_datos_botones_y_subproductos_con_su_sku(self):
        padre = self.producto("Camisa", price=1000, detail="Algodón")
        self.sub(padre, sku="CAM-0001")
        r = self.client.get(reverse("producto_detalle", args=[padre.pk]))
        self.assertContains(r, "Algodón")
        self.assertContains(r, "CAM-0001")
        self.assertContains(r, "nv-card-sku")
        self.assertContains(r, reverse("editar_producto", args=[padre.pk]))

    def test_detalle_de_subproducto_tiene_boton_volver_y_no_permite_sub_de_sub(self):
        padre = self.producto("Camisa")
        s = self.sub(padre)
        r = self.client.get(reverse("producto_detalle", args=[s.pk]))
        self.assertContains(r, reverse("producto_detalle", args=[padre.pk]))
        self.assertNotContains(r, reverse("subproducto_nuevo", args=[s.pk]))


class EditarTests(InventarioBase):
    def test_edicion_registra_auditoria_con_los_cambios(self):
        p = self.producto("Camisa", price=1000)
        r = self.client.post(reverse("editar_producto", args=[p.pk]), {
            "name_item": "Camisa roja", "category": "Ropa", "detail": "", "price": 1500,
        })
        self.assertEqual(r.json(), {"ok": True, "ver": p.pk})
        p.refresh_from_db()
        self.assertEqual((p.name_item, p.category, p.price), ("Camisa roja", "Ropa", 1500))
        a = Audit.objects.get()
        self.assertEqual(a.event_type, Audit.PRODUCT_UPDATED)
        self.assertIn("Camisa → Camisa roja", a.involved)
        self.assertIn("1000 → 1500", a.involved)
        self.assertEqual(a.user_mail, "dueno@a.cl")

    def test_sin_cambios_no_genera_auditoria(self):
        p = self.producto("Camisa", category="Ropa", price=1000)
        self.client.post(reverse("editar_producto", args=[p.pk]), {
            "name_item": "Camisa", "category": "Ropa", "detail": "", "price": 1000,
        })
        self.assertFalse(Audit.objects.exists())

    def test_el_stock_no_se_edita_desde_aqui(self):
        p = self.producto(stock=10)
        self.client.post(reverse("editar_producto", args=[p.pk]), {"name_item": "Camisa", "stock": 999})
        p.refresh_from_db()
        self.assertEqual(p.stock, 10)


class SubproductoTests(InventarioBase):
    def test_flujo_en_dos_pasos(self):
        padre = self.producto("Camisa", price=1000, category="Ropa")
        url = reverse("subproducto_nuevo", args=[padre.pk])
        r = self.client.post(url, {"accion": "continuar", "code_sku": "cam-0001", "confirmado": "1"})
        self.assertEqual(r.context["paso"], 2)
        self.assertContains(r, "CAM-0001")  # normalizado a mayúsculas
        r = self.client.post(url, {"accion": "crear", "code_sku": "CAM-0001",
                                   "stock": 3, "detail": "Talla M", "confirmado": "1"})
        self.assertEqual(r.json(), {"ok": True, "ver": padre.pk})
        s = Item.objects.get(code_sku="CAM-0001")
        self.assertEqual((s.parent, s.name_item, s.category, s.price, s.stock, s.detail),
                         (padre, "Camisa", "Ropa", 1000, 3, "Talla M"))
        padre.refresh_from_db()
        self.assertEqual(padre.stock, 3)
        a = Audit.objects.get(event_type=Audit.SUBPRODUCT_CREATED)
        self.assertEqual((a.move_quantity, a.past_count), (3, 0))

    def test_generar_sku(self):
        padre = self.producto("Camisa")
        r = self.client.post(reverse("subproducto_nuevo", args=[padre.pk]),
                             {"accion": "generar", "confirmado": "1"})
        self.assertRegex(r.context["form1"].initial["code_sku"], r"^CAM-[A-Z0-9]{4}$")

    def test_sku_duplicado_en_la_empresa_se_rechaza(self):
        padre = self.producto("Camisa")
        self.sub(padre, sku="CAM-0001")
        url = reverse("subproducto_nuevo", args=[padre.pk])
        r = self.client.post(url, {"accion": "continuar", "code_sku": "CAM-0001"})
        self.assertEqual(r.context["paso"], 1)
        r = self.client.post(url, {"accion": "crear", "code_sku": "CAM-0001", "stock": 1})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(es_json(r))
        self.assertEqual(Item.objects.filter(code_sku="CAM-0001").count(), 1)

    def test_mismo_sku_en_otra_empresa_si_se_permite(self):
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        self.sub(self.producto("Camisa", empresa=ajeno.company))
        padre = self.producto("Camisa")
        r = self.client.post(reverse("subproducto_nuevo", args=[padre.pk]),
                             {"accion": "crear", "code_sku": "CAM-0001", "stock": 1, "confirmado": "1"})
        self.assertTrue(r.json()["ok"])

    def test_no_existen_subproductos_de_subproductos(self):
        s = self.sub(self.producto("Camisa"))
        self.assertEqual(self.client.get(reverse("subproducto_nuevo", args=[s.pk])).status_code, 404)

    def test_cambios_del_padre_se_propagan_y_se_auditan(self):
        padre = self.producto("Camisa", price=1000)
        s = self.sub(padre)
        self.client.post(reverse("editar_producto", args=[padre.pk]), {
            "name_item": "Camisa azul", "category": "", "detail": "", "price": 1200,
        })
        s.refresh_from_db()
        self.assertEqual((s.name_item, s.price), ("Camisa azul", 1200))
        self.assertEqual(Audit.objects.filter(event_type=Audit.PRODUCT_UPDATED).count(), 1)
        self.assertEqual(Audit.objects.filter(event_type=Audit.SUBPRODUCT_UPDATED).count(), 1)

    def test_el_subproducto_solo_edita_su_detalle(self):
        padre = self.producto("Camisa", price=1000)
        s = self.sub(padre)
        self.client.post(reverse("editar_producto", args=[s.pk]),
                         {"code_sku": s.code_sku, "detail": "Talla L", "name_item": "Hackeado", "price": 1})
        s.refresh_from_db()
        self.assertEqual((s.detail, s.name_item, s.price), ("Talla L", "Camisa", 1000))
        self.assertEqual(Audit.objects.get().event_type, Audit.SUBPRODUCT_UPDATED)


class EliminarTests(InventarioBase):
    def test_elimina_y_audita(self):
        p = self.producto(stock=7)
        r = self.client.post(reverse("eliminar_producto", args=[p.pk]))
        self.assertEqual(r.json(), {"ok": True, "ver": None})
        self.assertFalse(Item.objects.exists())
        a = Audit.objects.get()
        self.assertEqual((a.event_type, a.move_quantity, a.past_count),
                         (Audit.PRODUCT_DELETED, -7, 7))

    def test_eliminar_el_padre_elimina_subproductos_y_audita_cada_uno(self):
        padre = self.producto(stock=7)
        self.sub(padre, stock=2)
        self.client.post(reverse("eliminar_producto", args=[padre.pk]))
        self.assertFalse(Item.objects.exists())
        self.assertEqual(Audit.objects.filter(event_type=Audit.PRODUCT_DELETED).count(), 1)
        e = Audit.objects.get(event_type=Audit.SUBPRODUCT_DELETED)
        self.assertEqual((e.move_quantity, e.past_count), (-2, 2))

    def test_eliminar_un_subproducto_actualiza_stock_del_padre_y_reabre_el_original(self):
        padre = self.producto(stock=8)
        s1 = self.sub(padre, sku="CAM-0001", stock=3)
        self.sub(padre, sku="CAM-0002", stock=5)
        r = self.client.post(reverse("eliminar_producto", args=[s1.pk]))
        self.assertEqual(r.json(), {"ok": True, "ver": padre.pk})
        padre.refresh_from_db()
        self.assertEqual(padre.stock, 5)
        self.assertFalse(Item.objects.filter(pk=s1.pk).exists())

    def test_historial_previo_se_conserva(self):
        self.client.post(reverse("producto_nuevo"), {"name_item": "Cable", "stock": 5})
        p = Item.objects.get()
        self.client.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 8})
        self.client.post(reverse("eliminar_producto", args=[p.pk]))
        eventos = set(Audit.objects.values_list("event_type", flat=True))
        self.assertEqual(eventos, {Audit.PRODUCT_CREATED, Audit.STOCK_UPDATED, Audit.PRODUCT_DELETED})


class AuditoriaTests(InventarioBase):
    def test_solo_el_propietario_ve_la_auditoria_de_su_empresa(self):
        self.client.post(reverse("producto_nuevo"), {"name_item": "Camisa", "stock": 4})
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        Audit.objects.create(company=ajeno.company, event_type=Audit.PRODUCT_CREATED,
                             involved="Secreto", user_mail="otro@b.cl")
        r = self.client.get(reverse("auditoria"))
        self.assertContains(r, "Camisa")
        self.assertNotContains(r, "Secreto")

        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        self.assertEqual(self.client.get(reverse("auditoria")).status_code, 403)
        self.client.logout()
        self.assertRedirects(self.client.get(reverse("auditoria")), reverse("login"))


class ActualizarStockTests(InventarioBase):
    def post_stock(self, item, stock):
        return self.client.post(reverse("actualizar_stock", args=[item.pk]), {"stock": stock})

    def test_actualiza_stock_de_producto_y_audita(self):
        p = self.producto(stock=10)
        r = self.post_stock(p, 15)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {
            "ok": True,
            "hubo_cambios": True,
            "stock": 15,
            "parent_id": None,
            "parent_stock": None,
        })
        p.refresh_from_db()
        self.assertEqual(p.stock, 15)
        a = Audit.objects.get()
        self.assertEqual(a.event_type, Audit.STOCK_UPDATED)
        self.assertEqual((a.move_quantity, a.past_count, a.user_mail), (5, 10, "dueno@a.cl"))

    def test_sin_cambios_no_genera_auditoria(self):
        p = self.producto(stock=10)
        r = self.post_stock(p, 10)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["hubo_cambios"], False)
        self.assertFalse(Audit.objects.exists())

    def test_limites_cero_y_9999(self):
        p = self.producto(stock=10)
        self.assertEqual(self.post_stock(p, 0).status_code, 200)
        p.refresh_from_db()
        self.assertEqual(p.stock, 0)

        self.assertEqual(self.post_stock(p, 9999).status_code, 200)
        p.refresh_from_db()
        self.assertEqual(p.stock, 9999)

        for invalido in (-1, 10000, "abc", ""):
            r = self.post_stock(p, invalido)
            self.assertEqual(r.status_code, 400, invalido)
        p.refresh_from_db()
        self.assertEqual(p.stock, 9999)

    def test_actualiza_subproducto_y_recalcula_stock_del_padre(self):
        padre = self.producto("Camisa", stock=8)
        s1 = self.sub(padre, sku="CAM-0001", stock=3)
        self.sub(padre, sku="CAM-0002", stock=5)

        r = self.post_stock(s1, 10)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {
            "ok": True,
            "hubo_cambios": True,
            "stock": 10,
            "parent_id": padre.pk,
            "parent_stock": 15,
        })
        padre.refresh_from_db()
        self.assertEqual(padre.stock, 15)
        a = Audit.objects.get()
        self.assertEqual(a.event_type, Audit.SUBPRODUCT_STOCK_UPDATED)
        self.assertEqual((a.move_quantity, a.past_count), (7, 3))

    def test_no_permite_editar_stock_directamente_en_padre_con_subproductos(self):
        padre = self.producto("Camisa", stock=3)
        self.sub(padre, sku="CAM-0001", stock=3)
        r = self.post_stock(padre, 50)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()["ok"])
        padre.refresh_from_db()
        self.assertEqual(padre.stock, 3)
        self.assertFalse(Audit.objects.exists())

    def test_suma_mayor_a_9999_se_muestra_como_mas_9999(self):
        padre = self.producto("Camisa", stock=12000)
        self.sub(padre, sku="CAM-0001", stock=6000)
        self.sub(padre, sku="CAM-0002", stock=6000)

        r_inv = self.client.get(reverse("inventario"))
        self.assertContains(r_inv, "+9999 Unidades")

        r_det = self.client.get(reverse("producto_detalle", args=[padre.pk]))
        self.assertContains(r_det, "+9999 unidades")

    def test_permisos_y_metodo_http(self):
        p = self.producto(stock=10)
        # GET no permitido
        self.assertEqual(self.client.get(reverse("actualizar_stock", args=[p.pk])).status_code, 405)

        # Lector no puede actualizar stock
        self.client.force_login(self.crear("lector@a.cl", "Lector"))
        self.assertEqual(self.post_stock(p, 20).status_code, 403)
        p.refresh_from_db()
        self.assertEqual(p.stock, 10)

        # Operativo sí tiene update_stock
        self.client.force_login(self.crear("op@a.cl", "Operativo"))
        self.assertEqual(self.post_stock(p, 20).status_code, 200)
        p.refresh_from_db()
        self.assertEqual(p.stock, 20)

    def test_aislamiento_entre_empresas(self):
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        ajeno_item = self.producto("Secreto", stock=10, empresa=ajeno.company)
        r = self.post_stock(ajeno_item, 50)
        self.assertEqual(r.status_code, 404)
        ajeno_item.refresh_from_db()
        self.assertEqual(ajeno_item.stock, 10)

    def test_decimal_rechazado(self):
        p = self.producto(stock=10)
        self.assertEqual(self.post_stock(p, "2.5").status_code, 400)

    def test_falla_auditoria_revierte_stock(self):
        p = self.producto(stock=40)
        with mock.patch("inventory.services._registrar", side_effect=RuntimeError("fallo")):
            with self.assertRaises(RuntimeError):
                self.post_stock(p, 50)
        p.refresh_from_db()
        self.assertEqual(p.stock, 40)

    def test_producto_inexistente_y_campos_extra(self):
        r = self.client.post(reverse("actualizar_stock", args=[99999]), {"stock": 100})
        self.assertEqual(r.status_code, 404)
        p = self.producto(stock=10)
        self.client.post(reverse("actualizar_stock", args=[p.pk]),
                         {"stock": 12, "tipo": "ILEGAL", "company": 22222222, "producto_id": 99999})
        p.refresh_from_db()
        self.assertEqual((p.stock, p.company), (12, self.empresa))

    def test_doble_envio_no_duplica(self):
        p = self.producto(stock=20)
        self.post_stock(p, 25)
        r = self.post_stock(p, 25)
        self.assertFalse(r.json()["hubo_cambios"])
        self.assertEqual(Audit.objects.count(), 1)


@skipUnless(connection.vendor == "postgresql", "select_for_update requiere PostgreSQL")
class ConcurrenciaTests(TransactionTestCase):
    serialized_rollback = True

    def test_dos_actualizaciones_simultaneas_quedan_consistentes(self):
        from accounts.models import Company, Role, User
        from inventory import services
        empresa = Company.objects.create(rut_company=11111111, dv="1", name_company="E")
        u = User.objects.create_user("d@a.cl", "ClaveSegura123!", company=empresa,
                                     role=Role.objects.get(name_role="Propietario"),
                                     name_user="N", surname_user="S", is_owner=True)
        p = Item.objects.create(company=empresa, name_item="X", stock=10)
        barrera = threading.Barrier(2)

        def tarea(valor):
            barrera.wait()
            try:
                services.actualizar_stock(u, p.pk, valor)
            finally:
                connection.close()

        hilos = [threading.Thread(target=tarea, args=(v,)) for v in (3, 7)]
        [h.start() for h in hilos]; [h.join() for h in hilos]

        p.refresh_from_db()
        self.assertIn(p.stock, (3, 7))
        a1, a2 = Audit.objects.order_by("id_audit")
        self.assertEqual(a1.past_count, 10)
        self.assertEqual(a2.past_count, a1.past_count + a1.move_quantity)
        self.assertGreaterEqual(p.stock, 0)


class AjusteStockTests(InventarioBase):  # Función 4
    def post(self, item, stock, ajuste=True):
        datos = {"stock": stock}
        if ajuste:
            datos["tipo"] = "ajuste"
        return self.client.post(reverse("actualizar_stock", args=[item.pk]), datos)

    def test_ajuste_baja_y_registra_baja_de_stock(self):
        p = self.producto(stock=10)
        self.assertEqual(self.post(p, 7).status_code, 200)
        p.refresh_from_db()
        self.assertEqual(p.stock, 7)
        a = Audit.objects.get()
        self.assertEqual((a.event_type, a.move_quantity, a.past_count), (Audit.STOCK_ADJUSTED, -3, 10))
        self.assertEqual((a.evento_legible, a.stock_legible), ("Baja de stock", "10 → 7"))

    def test_ajuste_no_puede_subir(self):
        p = self.producto(stock=10)
        self.assertEqual(self.post(p, 12).status_code, 400)
        p.refresh_from_db()
        self.assertEqual(p.stock, 10)
        self.assertFalse(Audit.objects.exists())

    def test_ajuste_de_subproducto_recalcula_padre(self):
        padre = self.producto(stock=5)
        s = self.sub(padre, stock=5)
        r = self.post(s, 2)
        self.assertEqual(r.json()["parent_stock"], 2)
        self.assertEqual(Audit.objects.get().event_type, Audit.SUBPRODUCT_STOCK_ADJUSTED)

    def test_ajuste_no_cuenta_como_venta_en_dashboard(self):
        p = self.producto(category="Ropa", price=1000, stock=10)
        self.post(p, 7)                  # baja sin venta: -3
        self.post(p, 5, ajuste=False)    # venta: -2
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual(sum(series[0]["unidades"]), 2)
        self.assertEqual(sum(series[0]["ingresos"]), 2000)


class GrupoTests(InventarioBase):  # Funciones 2 y 3
    def test_crear_como_grupo_ignora_stock(self):
        r = self.client.post(reverse("producto_nuevo"),
                             {"name_item": "Polera", "es_grupo": "on", "stock": "abc"})
        p = Item.objects.get()
        self.assertEqual(r.json(), {"ok": True, "ver": p.pk})
        self.assertEqual((p.is_group, p.stock), (True, 0))

    def test_grupo_vacio_sin_controles_de_stock_ni_reposicion(self):
        p = self.producto("Polera", stock=0, is_group=True)
        self.assertEqual(self.client.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 5}).status_code, 400)
        r = self.client.get(reverse("inventario"))
        self.assertContains(r, "Suma de")
        self.assertNotContains(r, reverse("actualizar_stock", args=[p.pk]))
        self.assertContains(self.client.get(reverse("producto_detalle", args=[p.pk])), "Grupo vacío")
        nombres = [x["nombre"] for x in self.client.get(reverse("home")).context["por_reponer"]]
        self.assertNotIn("Polera", nombres)

    def test_convertir_exige_confirmacion(self):
        p = self.producto(stock=8)
        url = reverse("subproducto_nuevo", args=[p.pk])
        self.assertTemplateUsed(self.client.get(url), "inventory/fragmentos/subproducto_confirmar.html")
        r = self.client.post(url, {"accion": "crear", "code_sku": "CAM-0001", "stock": 2})  # POST directo
        self.assertFalse(es_json(r))
        p.refresh_from_db()
        self.assertEqual((p.is_group, p.stock), (False, 8))
        self.assertFalse(Item.objects.filter(code_sku="CAM-0001").exists())

    def test_convertir_confirmado_registra_stock_perdido(self):
        p = self.producto(stock=8)
        r = self.client.post(reverse("subproducto_nuevo", args=[p.pk]),
                             {"accion": "crear", "code_sku": "CAM-0001", "stock": 2, "confirmado": "1"})
        self.assertTrue(r.json()["ok"])
        p.refresh_from_db()
        self.assertEqual((p.is_group, p.stock), (True, 2))
        baja = Audit.objects.get(event_type=Audit.STOCK_ADJUSTED)
        self.assertEqual((baja.move_quantity, baja.past_count, baja.item_id), (-8, 8, p.pk))
        self.assertIn("Convertido en grupo", baja.involved)

    def test_convertir_sin_stock_no_registra_baja(self):
        p = self.producto(stock=0)
        self.client.post(reverse("subproducto_nuevo", args=[p.pk]),
                         {"accion": "crear", "code_sku": "CAM-0001", "stock": 1, "confirmado": "1"})
        self.assertFalse(Audit.objects.filter(event_type=Audit.STOCK_ADJUSTED).exists())

    def test_grupo_existente_va_directo_al_paso_1(self):
        p = self.producto(stock=0, is_group=True)
        r = self.client.get(reverse("subproducto_nuevo", args=[p.pk]))
        self.assertTemplateUsed(r, "inventory/fragmentos/subproducto.html")
        self.assertEqual(r.context["paso"], 1)


class EditarSkuTests(InventarioBase):  # Función 5
    def editar(self, s, sku, detail=""):
        return self.client.post(reverse("editar_producto", args=[s.pk]), {"code_sku": sku, "detail": detail})

    def test_cambia_sku_en_mayusculas_y_audita(self):
        s = self.sub(self.producto("Camisa"), sku="CAM-0001")
        self.assertTrue(self.editar(s, "cam-9999").json()["ok"])
        s.refresh_from_db()
        self.assertEqual(s.code_sku, "CAM-9999")
        a = Audit.objects.get()
        self.assertIn("Código SKU: CAM-0001 → CAM-9999", a.involved)
        self.assertEqual(a.detalle_evento, "Código SKU")

    def test_sku_de_otro_item_rechazado_y_propio_permitido(self):
        padre = self.producto("Camisa")
        s1 = self.sub(padre, sku="CAM-0001")
        self.sub(padre, sku="CAM-0002")
        self.assertFalse(es_json(self.editar(s1, "CAM-0002")))        # duplicado
        self.assertFalse(es_json(self.editar(s1, "CAM 01")))          # formato inválido
        self.assertTrue(self.editar(s1, "CAM-0001", "Talla L").json()["ok"])  # su propio SKU
        s1.refresh_from_db()
        self.assertEqual((s1.code_sku, s1.detail), ("CAM-0001", "Talla L"))

    def test_mismo_sku_que_otra_empresa_permitido(self):
        ajeno = self.crear("otro@b.cl", "Propietario", rut=22222222, dv="2", owner=True)
        self.sub(self.producto("X", empresa=ajeno.company), sku="CAM-9999")
        s = self.sub(self.producto("Camisa"), sku="CAM-0001")
        self.assertTrue(self.editar(s, "CAM-9999").json()["ok"])

    def test_dashboard_conserva_ventas_tras_cambiar_sku(self):
        padre = self.producto("Camisa", category="Ropa", price=1000, stock=0)
        s = self.sub(padre, sku="CAM-0001", stock=10)
        self.client.post(reverse("actualizar_stock", args=[s.pk]), {"stock": 7})  # venta de 3
        self.editar(s, "CAM-9999")
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual([x["categoria"] for x in series], ["Ropa"])
        self.assertEqual(sum(series[0]["ingresos"]), 3000)


class CopiaAuditoriaTests(InventarioBase):  # arreglo de fondo
    def test_producto_eliminado_conserva_categoria_e_ingresos(self):
        p = self.producto("Camisa", category="Ropa", price=1000, stock=10)
        self.client.post(reverse("actualizar_stock", args=[p.pk]), {"stock": 7})
        self.client.post(reverse("eliminar_producto", args=[p.pk]))
        self.assertTrue(Audit.objects.filter(item__isnull=True, category="Ropa").exists())  # SET_NULL
        series = self.client.get(reverse("home")).context["reportes_data"]["series"]
        self.assertEqual([x["categoria"] for x in series], ["Ropa"])
        self.assertEqual(sum(series[0]["ingresos"]), 3000)


class SubirFotoTests(InventarioBase):  # Función 1
    def test_boton_bloqueado_en_crear_y_subproducto(self):
        self.assertContains(self.client.get(reverse("producto_nuevo")), "Próximamente...")
        p = self.producto("Camisa", stock=0, is_group=True)
        r = self.client.post(reverse("subproducto_nuevo", args=[p.pk]),
                             {"accion": "continuar", "code_sku": "CAM-0001"})
        self.assertEqual(r.context["paso"], 2)
        self.assertContains(r, "Próximamente...")