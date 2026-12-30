from __future__ import annotations

import json
import os
import time
from typing import Any

from src.ai import analizar_con_fallback, extraer_thumbnails, verificar_reforma_y_fotos_ia
from src.filters import (
    DIAS_MAX_PUBLICACION,
    M2_MIN,
    PRECIO_MAX,
    PRECIO_PARKING_OBLIGATORIO,
    clasificar,
    dentro_de_ultimas_semanas,
    es_anuncio_gancho,
    norm_text,
)
from src.realty import RealtyPool, buscar_anuncios, es_ficha_valida
from src.storage import (
    borrar_cola,
    borrar_pendiente_ia,
    contar_cola,
    contar_pendientes_ia,
    contar_vistos,
    en_cola_o_pendiente,
    get_conn,
    get_vistos_map,
    guardar_pendiente_ia,
    listar_cola,
    listar_pendientes_ia,
    upsert_cola,
    upsert_visto,
)
from src.telegram_notifier import enviar_informe_telegram

ZONAS = [
    {"nombre": "Arganzuela", "locationId": "0-EU-ES-28-07-001-079-02", "filtrar_barrio": False},
    {"nombre": "Latina (Puerta del Ángel)", "locationId": "0-EU-ES-28-07-001-079-10", "filtrar_barrio": True},
]


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _score_apto(p: dict[str, Any], mediana: int | None) -> float:
    base = float(p.get("puntuacion") or 0)
    precio = p.get("precio")
    m2 = p.get("m2")
    if p.get("parking") is True:
        base += 10.0
    elif precio and precio > PRECIO_PARKING_OBLIGATORIO:
        base -= 15.0
    if (p.get("planta") or 0) >= 3:
        base += 5.0
    if mediana and precio and m2 and m2 > 0:
        ratio = (precio / m2) / mediana
        if ratio <= 0.90:
            base += 10.0
        elif ratio >= 1.20:
            base -= 12.0
    return base


def main() -> None:
    raw_keys = os.environ.get("REALTY_KEYS", "")
    realty_keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
    gemini_key = (os.environ.get("GEMINI_KEY") or "").strip()
    claude_key = (os.environ.get("CLAUDE_KEY") or "").strip()
    max_fichas = _env_int("MAX_FICHAS", 40)
    max_pendientes = _env_int("MAX_PENDIENTES", 15)

    pool = RealtyPool(realty_keys)
    conn = get_conn()
    vistos_map = get_vistos_map(conn)
    precios_m2: list[float] = []
    errores: list[str] = []
    modelos_usados: set[str] = set()
    thumbs_por_id: dict[str, list[str]] = {}

    for zona in ZONAS:
        try:
            datos = pool.get(
                "search/bylocation",
                {
                    "locationId": zona["locationId"],
                    "searchType": "For_Sale",
                    "propertyType": "flat,penthouse,duplex",
                    "priceRange": f"max:{PRECIO_MAX}",
                    "sizeRange": f"min:{M2_MIN}",
                    "bedrooms": "2,3,4",
                    "elevator": "true",
                    "floorHeights": "topFloor,intermediateFloor",
                    "sortOrder": "Newest",
                    "resultCount": 50,
                    "locale": "es",
                },
            )
            anuncios = buscar_anuncios(datos, [])
            for a in anuncios:
                prop_id = str(a.get("propertyCode") or "").strip()
                if not prop_id or not dentro_de_ultimas_semanas(a, DIAS_MAX_PUBLICACION):
                    continue
                if es_anuncio_gancho(a):
                    continue
                if zona["filtrar_barrio"]:
                    texto_zona = norm_text(
                        " ".join(
                            str(a.get(k) or "")
                            for k in ("neighborhood", "district", "address", "municipality", "title")
                        )
                    )
                    if texto_zona and "puerta del angel" not in texto_zona and "28011" not in texto_zona:
                        continue

                precio = a.get("price")
                size = a.get("size")
                try:
                    precio_num = float(precio) if precio is not None else None
                    size_num = float(size) if size is not None else None
                except (TypeError, ValueError):
                    precio_num, size_num = None, None

                if precio_num and size_num:
                    pm2 = precio_num / size_num
                    if 1000 <= pm2 <= 15000:
                        precios_m2.append(pm2)
                if precio_num and precio_num > PRECIO_MAX:
                    continue
                if size_num and size_num < M2_MIN:
                    continue

                prev_precio = vistos_map.get(prop_id)
                es_nuevo = prop_id not in vistos_map
                bajada = bool(prev_precio and precio_num and precio_num <= prev_precio * 0.95)
                if (es_nuevo or bajada) and not en_cola_o_pendiente(conn, prop_id):
                    prop_type = str(a.get("propertyType", "")).lower()
                    tipo_bonus = 15.0 if ("penthouse" in prop_type or "duplex" in prop_type) else 0.0
                    rebaja_bonus = 20.0 if bajada else 0.0
                    pm2_bonus = (
                        max(0.0, 6000.0 - (precio_num / size_num)) / 200.0
                        if (precio_num and size_num)
                        else 0.0
                    )
                    parking_bonus = (
                        10.0
                        if (precio_num and precio_num > PRECIO_PARKING_OBLIGATORIO and a.get("hasParkingSpace") is True)
                        else 0.0
                    )
                    upsert_cola(conn, prop_id, tipo_bonus + rebaja_bonus + pm2_bonus + parking_bonus, 0)
            conn.commit()
        except Exception as exc:
            errores.append(f"{zona['nombre']}: {exc}")

    precios_m2.sort()
    mediana = int(precios_m2[len(precios_m2) // 2]) if precios_m2 else None

    aptos: list[dict[str, Any]] = []
    dudosos: list[dict[str, Any]] = []
    descartados = 0
    procesados_ok = 0

    for item in listar_pendientes_ia(conn, max_pendientes):
        prop_id = item["id"]
        ficha = json.loads(item["ficha_json"])
        thumbs_por_id[prop_id] = extraer_thumbnails(ficha, limite=4)
        try:
            p = analizar_con_fallback(ficha, mediana, gemini_key, claude_key)
            p["url"] = f"https://www.idealista.com/inmueble/{prop_id}/"
            if p.get("_modelo"):
                modelos_usados.add(p["_modelo"])
            estado = clasificar(p)
            if estado == "apto":
                aptos.append(p)
            elif estado == "dudoso":
                dudosos.append(p)
            else:
                descartados += 1
            upsert_visto(conn, prop_id, p.get("precio"))
            borrar_pendiente_ia(conn, prop_id)
            procesados_ok += 1
        except Exception as exc:
            intentos = int(item["intentos_ia"]) + 1
            if intentos >= 3:
                borrar_pendiente_ia(conn, prop_id)
                errores.append(f"Pendiente IA {prop_id} descartado: {exc}")
            else:
                guardar_pendiente_ia(conn, prop_id, ficha, intentos)
                errores.append(f"Pendiente IA {prop_id} ({intentos}/3): {exc}")
        conn.commit()

    lote = listar_cola(conn, max_fichas)
    for idx, item in enumerate(lote):
        prop_id = item["id"]
        try:
            ficha = pool.get("details/byid", {"propertyCode": prop_id, "locale": "es"})
            if not es_ficha_valida(ficha):
                raise RuntimeError("Ficha vacía o inválida")
            thumbs_por_id[prop_id] = extraer_thumbnails(ficha, limite=4)
            try:
                p = analizar_con_fallback(ficha, mediana, gemini_key, claude_key)
                p["url"] = f"https://www.idealista.com/inmueble/{prop_id}/"
                if p.get("_modelo"):
                    modelos_usados.add(p["_modelo"])
                estado = clasificar(p)
                if estado == "apto":
                    aptos.append(p)
                elif estado == "dudoso":
                    dudosos.append(p)
                else:
                    descartados += 1
                upsert_visto(conn, prop_id, p.get("precio"))
                borrar_cola(conn, prop_id)
                procesados_ok += 1
            except Exception as exc_ia:
                guardar_pendiente_ia(conn, prop_id, ficha, 1)
                borrar_cola(conn, prop_id)
                errores.append(f"Ficha {prop_id} a pendientes IA: {exc_ia}")
        except Exception as exc_realty:
            intentos = int(item["intentos"]) + 1
            if "Todas las claves RealtyAPI" in str(exc_realty):
                errores.append(str(exc_realty))
                conn.commit()
                break
            if intentos >= 2:
                borrar_cola(conn, prop_id)
                errores.append(f"Ficha {prop_id} descartada Realty: {exc_realty}")
            else:
                upsert_cola(conn, prop_id, float(item["score"]) - 50.0, intentos)
                errores.append(f"Ficha {prop_id} reintento {intentos}: {exc_realty}")

        conn.commit()
        if idx < len(lote) - 1:
            time.sleep(max(1.0, 4.0 / max(1, pool.alive_count)))

    aptos_verificados: list[dict[str, Any]] = []
    for p in aptos:
        prop_id = str(p.get("url") or "").rstrip("/").split("/")[-1]
        thumbs = thumbs_por_id.get(prop_id, [])
        check = verificar_reforma_y_fotos_ia(p, thumbs, gemini_key, claude_key)
        if check["estado"] == "apto":
            aptos_verificados.append(p)
        elif check["estado"] == "dudoso":
            p["_motivo_duda"] = check["motivo"] or "fotos IA, verificar estado"
            dudosos.append(p)
        else:
            descartados += 1
    aptos = aptos_verificados

    aptos.sort(key=lambda p: _score_apto(p, mediana), reverse=True)
    aptos_mostrar = aptos[:20]

    # No enviar Telegram si no hay pisos revisados ni candidatos (ni dudosos)
    if procesados_ok == 0 and not aptos_mostrar and not dudosos:
        conn.close()
        return

    resumen = (
        f"Pisos de hoy (máx. 20) — "
        f"Revisados OK: {procesados_ok} · Aptos: {len(aptos_mostrar)}/{len(aptos)} · "
        f"Dudosos: {len(dudosos)} · Descartados: {descartados} · "
        f"En cola: {contar_cola(conn)} · Pendientes IA: {contar_pendientes_ia(conn)} · "
        f"Vistos: {contar_vistos(conn)} · "
        f"Claves Realty vivas: {pool.alive_count}/{len(pool.keys)} · "
        f"Modelos: {', '.join(sorted(modelos_usados)) or 'ninguno'}"
        f"{f' · Mediana: {mediana} €/m²' if mediana else ''}"
    )
    enviar_informe_telegram(resumen, aptos_mostrar, dudosos, errores)
    conn.close()


if __name__ == "__main__":
    main()
