"""
Lector de partidos de la web de la Liga Nacional (laliganacional.com.ar/laliga/partido/...)

Extrae de la página de un partido:
  - Planilla de cada equipo (datos estructurados que trae cada fila de la tabla).
  - Play-by-play completo (elementos <li class="accion ...">).
  - Parciales por cuarto (del marcador del play-by-play).
  - Quintetos de IDSC: stints con minutos y puntos a favor / en contra.

Todo se valida contra el resultado final antes de devolverse.
Uso:  python lnb_partido.py archivo.html     (o una URL)  → imprime el resumen.
"""
import html as htmlmod
import json
import re
import sys

IDSC_EQUIPO_ID = 114628
IDSC_KEYWORDS = ('independiente',)


class PartidoError(Exception):
    pass


# ── utilidades ────────────────────────────────────────────────────────────────

def _txt(s):
    return re.sub(r'\s+', ' ', htmlmod.unescape(re.sub(r'<[^>]+>', ' ', s or ''))).strip()


def _mmss_to_min(t):
    m = re.match(r'^\s*(\d+):(\d{2})\s*$', str(t or ''))
    return int(m.group(1)) + int(m.group(2)) / 60 if m else 0.0


def _clock_to_sec(t):
    """'00:09:43' (tiempo restante, hh:mm:ss) -> segundos restantes."""
    p = [int(x) for x in t.split(':')]
    while len(p) < 3:
        p.insert(0, 0)
    return p[0] * 3600 + p[1] * 60 + p[2]


def _period_len(q):
    return 600 if q <= 4 else 300


# ── planilla ──────────────────────────────────────────────────────────────────

def parse_box(page):
    dec = json.JSONDecoder()
    rows = []
    for m in re.finditer(r'onclick="EstadisticasComponente\(', page):
        end = page.index('"', m.end())
        obj, _ = dec.raw_decode(htmlmod.unescape(page[m.end():end]))
        rows.append(obj)
    if not rows:
        raise PartidoError('No encontré la planilla (EstadisticasComponente) en la página.')
    equipos = {}
    for m in re.finditer(r'<div class="nombre-equipo p-3">\s*<img src="/escudos/\d+/(\d+)[^"]*" alt="([^"]+)"', page):
        equipos[int(m.group(1))] = htmlmod.unescape(m.group(2))
    out = {}
    for r in rows:
        eid = r.get('IdEquipo')
        if not eid:          # filas de totales
            continue
        t2, t3, tl = r.get('TirosDos') or {}, r.get('TirosTres') or {}, r.get('TirosLibres') or {}
        p = {
            'n': r.get('Nombre'), 'completo': r.get('NombreCompleto'), 'dorsal': r.get('Dorsal'),
            'titular': bool(r.get('CincoInicial')), 'min': round(_mmss_to_min(r.get('TiempoJuego')), 2),
            'pts': r.get('Puntos', 0),
            't2': [t2.get('Aciertos', 0), t2.get('Totales', 0)],
            't3': [t3.get('Aciertos', 0), t3.get('Totales', 0)],
            'tl': [tl.get('Aciertos', 0), tl.get('Totales', 0)],
            'ro': r.get('ReboteOfensivo', 0), 'rd': r.get('ReboteDefensivo', 0),
            'ast': r.get('Asistencias', 0), 'rec': r.get('Recuperaciones', 0), 'perd': r.get('Perdidas', 0),
            'tap': r.get('TaponCometido', 0), 'tapr': r.get('TaponRecibido', 0),
            'fcom': r.get('FaltaCometida', 0), 'frec': r.get('FaltaRecibida', 0),
            'val': r.get('Valoracion', 0), 'mm': r.get('MasMenos', 0),
        }
        out.setdefault(eid, {'id': eid, 'nombre': equipos.get(eid, str(eid)), 'jugadores': []})['jugadores'].append(p)
    return out


# ── play-by-play ──────────────────────────────────────────────────────────────

LI_RE = re.compile(r'<li class="accion ([a-z]*) ([A-Z0-9\-]+) accion-(\d+)">(.*?)</li>', re.S)


def parse_pbp(page):
    acts = []
    for lado, tipo, aid, body in LI_RE.findall(page):
        infos = re.findall(r'<span class="informacion">(.*?)</span>\s*(?:<br\s*/?>|</div>)', body, re.S)
        jugador = None
        dorsal = q = rem = None
        marcador = None
        for raw in infos:
            t = _txt(raw)
            mq = re.search(r'Cuarto\s+(\d+)\s*-\s*(\d{2}:\d{2}:\d{2})', t)
            if mq:
                q, rem = int(mq.group(1)), _clock_to_sec(mq.group(2))
                md = re.search(r'#(\d+)', t)
                dorsal = md.group(1) if md else None
            elif t and not re.search(r'\d{2}:\d{2}:\d{2} h\.', t) and not t.startswith('#'):
                jugador = t
        if dorsal is None:                   # en los cambios el dorsal va junto al título
            mt = re.search(r'<strong class="titulo">.*?<span>\s*#(\d+)\s*</span>', body, re.S)
            if mt:
                dorsal = mt.group(1)
        ms = re.search(r'informacionAdicional">\s*(\d+)\s*-\s*(\d+)\s*<', body)
        if ms:
            marcador = (int(ms.group(1)), int(ms.group(2)))
        mper = re.search(r'<span>\s*(\d+)\s*</span>', body) if tipo in ('FINAL-PERIODO', 'FINAL-PARTIDO') else None
        acts.append({'id': int(aid), 'lado': lado or None, 'tipo': tipo, 'jugador': jugador, 'dorsal': dorsal,
                     'q': q if q else (int(mper.group(1)) if mper else None), 'rem': rem, 'marcador': marcador})
    if not acts:
        raise PartidoError('No encontré el play-by-play en la página.')
    acts.sort(key=lambda a: a['id'])
    return acts


# ── análisis ──────────────────────────────────────────────────────────────────

def _idsc_side(box, acts):
    """Devuelve 'local' o 'visitante' para IDSC según quién figura en el play-by-play."""
    idsc = box.get(IDSC_EQUIPO_ID)
    if not idsc:
        raise PartidoError('IDSC no figura en la planilla de este partido.')
    apellidos = {(p['dorsal'], (p['n'] or '').split(',')[0].strip().upper()) for p in idsc['jugadores']}
    cnt = {'local': 0, 'visitante': 0}
    for a in acts:
        ap = (a['jugador'] or '').split(',')[0].strip().upper()
        if a['lado'] in cnt and any(d == a['dorsal'] and ap.startswith(x) for d, x in apellidos):
            cnt[a['lado']] += 1
    if not any(cnt.values()):
        raise PartidoError('No pude ubicar a IDSC en el play-by-play.')
    return max(cnt, key=cnt.get)


def quarters(acts, idsc_local):
    """Parciales [[idsc, rival], ...] a partir del marcador acumulado."""
    last = {}
    for a in acts:
        if a['marcador'] and a['q']:
            last[a['q']] = a['marcador']
    out, prev = [], (0, 0)
    for q in sorted(last):
        cur = last[q]
        loc, vis = cur[0] - prev[0], cur[1] - prev[1]
        out.append([loc, vis] if idsc_local else [vis, loc])
        prev = cur
    return out, prev


def lineups(acts, idsc_side, short_of):
    """short_of: {dorsal: nombre corto} de IDSC."""
    """Stints de IDSC: quinteto en cancha, tiempo y puntos a favor / en contra."""
    stints = []
    on = set()
    cur = None
    score = (0, 0)
    q_now = None

    def close(q, rem):
        nonlocal cur
        if cur:
            cur['hasta'] = rem
            cur['seg'] = cur['desde'] - rem
            if cur['seg'] > 0 or cur['pf'] or cur['pc']:
                stints.append(cur)
        cur = None

    def open_(q, rem):
        nonlocal cur
        cur = {'q': q, 'desde': rem, 'jugadores': sorted(short_of.get(x, x) for x in on), 'pf': 0, 'pc': 0}

    for a in acts:
        q, rem = a['q'], a['rem']
        if a['tipo'] == 'INICIO-PARTIDO' or q is None:
            continue                         # jugadas sin cuarto (tiempos muertos, flechas): no cambian el quinteto
        if q != q_now:                       # empieza un período: el quinteto se rearma con las ENTRA de las 10:00
            if cur:
                close(q_now, 0)
            q_now, on = q, set()
        if a['tipo'].startswith('CAMBIO-JUGADOR') and a['lado'] == idsc_side:
            if a['dorsal'] not in short_of:
                raise PartidoError(f"Cambio de IDSC con dorsal desconocido: #{a['dorsal']} {a['jugador']}")
            if cur and (cur['desde'] != rem or cur['pf'] or cur['pc']):
                close(q, rem)                # se guarda aunque dure 0 s si sumó puntos (ej. tiro libre entre cambios)
            elif cur:
                cur = None                   # quinteto de 0 s sin puntos: se descarta
            if a['tipo'].endswith('ENTRA'):
                on.add(a['dorsal'])
            else:
                on.discard(a['dorsal'])
            if len(on) == 5:
                open_(q, rem)
            continue
        if a['tipo'] in ('FINAL-PERIODO', 'FINAL-PARTIDO'):
            close(q, 0)
            continue
        if a['marcador']:
            loc, vis = a['marcador']
            dl, dv = loc - score[0], vis - score[1]
            score = (loc, vis)
            if cur is None and len(on) == 5:
                open_(q, rem)
            if cur:
                if idsc_side == 'local':
                    cur['pf'] += dl; cur['pc'] += dv
                else:
                    cur['pf'] += dv; cur['pc'] += dl
    if cur:
        close(q_now, 0)
    for s in stints:
        s['min'] = round(s['seg'] / 60, 2)
    return stints


def analizar(page):
    box = parse_box(page)
    acts = parse_pbp(page)
    side = _idsc_side(box, acts)
    idsc_local = side == 'local'
    idsc = box[IDSC_EQUIPO_ID]
    rival = next(v for k, v in box.items() if k != IDSC_EQUIPO_ID)
    cuartos, final = quarters(acts, idsc_local)
    pts_idsc, pts_rival = (final if idsc_local else (final[1], final[0]))
    short_of = {p['dorsal']: p['n'] for p in idsc['jugadores']}
    if len(short_of) != len(idsc['jugadores']):
        raise PartidoError('Hay dorsales repetidos en la planilla de IDSC')
    stints = lineups(acts, side, short_of)
    mf = re.search(r'(\d{2})/(\d{2})/(\d{4})', page)
    fecha = f'{mf.group(3)}-{mf.group(2)}-{mf.group(1)}' if mf else None
    periodos = len(cuartos)

    # ── validaciones ──
    errores = []
    if not any(a['tipo'] == 'FINAL-PARTIDO' for a in acts):
        errores.append('El partido todavía no terminó (no hay FINAL-PARTIDO en el play-by-play)')
    if sum(p['pts'] for p in idsc['jugadores']) != pts_idsc:
        errores.append(f'Planilla IDSC suma {sum(p["pts"] for p in idsc["jugadores"])} y el final es {pts_idsc}')
    if sum(p['pts'] for p in rival['jugadores']) != pts_rival:
        errores.append(f'Planilla rival suma {sum(p["pts"] for p in rival["jugadores"])} y el final es {pts_rival}')
    if [sum(x[0] for x in cuartos), sum(x[1] for x in cuartos)] != [pts_idsc, pts_rival]:
        errores.append('Los cuartos no suman el final')
    if [sum(s['pf'] for s in stints), sum(s['pc'] for s in stints)] != [pts_idsc, pts_rival]:
        errores.append(f'Quintetos suman {sum(s["pf"] for s in stints)}-{sum(s["pc"] for s in stints)} y el final es {pts_idsc}-{pts_rival}')
    total_seg = sum(_period_len(q) for q in range(1, periodos + 1))
    if sum(s['seg'] for s in stints) != total_seg:
        errores.append(f'Quintetos suman {sum(s["seg"] for s in stints)} s y el partido dura {total_seg} s')
    if any(len(s['jugadores']) != 5 for s in stints):
        errores.append('Hay quintetos que no tienen 5 jugadores')
    nombres_idsc = {p['n'] for p in idsc['jugadores']}
    if any(j not in nombres_idsc for s in stints for j in s['jugadores']):
        errores.append('Apareció un jugador que no es de IDSC en los quintetos')
    min_idsc = sum(p['min'] for p in idsc['jugadores'])
    if abs(min_idsc - total_seg / 60 * 5) > 1.0:
        errores.append(f'Minutos IDSC {min_idsc:.1f} ≠ {total_seg / 60 * 5:.0f}')

    return {
        'fecha': fecha, 'local': idsc_local, 'rival': rival['nombre'],
        'idsc': pts_idsc, 'rival_pts': pts_rival, 'cuartos': cuartos,
        'box': {p['n']: p for p in idsc['jugadores']},
        'box_rival': {p['n']: p for p in rival['jugadores']},
        'lineups': stints, 'periodos': periodos, 'errores': errores,
    }


def descargar(url):
    import requests
    r = requests.get(url, timeout=30, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
        'Accept-Language': 'es-AR,es;q=0.9'})
    r.raise_for_status()
    return r.text


if __name__ == '__main__':
    src = sys.argv[1]
    page = descargar(src) if src.startswith('http') else open(src, encoding='utf-8', errors='replace').read()
    d = analizar(page)
    print(f"{d['fecha']} · IDSC {'local' if d['local'] else 'visitante'} vs {d['rival']} · {d['idsc']}-{d['rival_pts']}")
    print('Cuartos:', d['cuartos'])
    print('Validaciones:', 'OK' if not d['errores'] else d['errores'])


# ── Lector genérico (cualquier partido de la liga) ────────────────────────────

def analizar_generico(page):
    """Planilla de los dos equipos + parciales, validado contra el resultado final.
    Devuelve dict compacto para la base de la liga, o lanza PartidoError."""
    box = parse_box(page)
    acts = parse_pbp(page)
    if not any(a['tipo'] == 'FINAL-PARTIDO' for a in acts):
        raise PartidoError('El partido todavía no terminó')
    if len(box) != 2:
        raise PartidoError(f'Se esperaban 2 equipos en la planilla y hay {len(box)}')
    final = (0, 0)
    for a in acts:
        if a['marcador']:
            final = a['marcador']
    ids = list(box)                       # la planilla trae primero al local
    sums = {k: sum(p['pts'] for p in box[k]['jugadores']) for k in ids}
    if sums[ids[0]] == final[0] and sums[ids[1]] == final[1]:
        loc, vis = ids
    elif sums[ids[1]] == final[0] and sums[ids[0]] == final[1]:
        vis, loc = ids
    else:
        raise PartidoError(f'Las planillas ({sums}) no cierran con el resultado {final}')
    cuartos, _ = quarters(acts, True)     # [[local, visitante], ...]
    if [sum(x[0] for x in cuartos), sum(x[1] for x in cuartos)] != list(final):
        raise PartidoError('Los cuartos no suman el resultado final')
    mf = re.search(r'(\d{2})/(\d{2})/(\d{4})', page)
    jug = []
    for k in (loc, vis):
        for p in box[k]['jugadores']:
            jug.append([k, p['n'], p['dorsal'], round(p['min'], 2), p['pts'], p['t2'][0], p['t2'][1], p['t3'][0], p['t3'][1],
                        p['tl'][0], p['tl'][1], p['ro'], p['rd'], p['ast'], p['rec'], p['perd'], p['tap'], p['fcom'], p['frec'], p['val']])
    return {
        'fecha': f'{mf.group(3)}-{mf.group(2)}-{mf.group(1)}' if mf else None,
        'local': {'id': loc, 'nombre': box[loc]['nombre'], 'pts': final[0]},
        'visitante': {'id': vis, 'nombre': box[vis]['nombre'], 'pts': final[1]},
        'cuartos': cuartos, 'jugadores': jug,
    }

# orden de columnas de 'jugadores' en analizar_generico
COLS = ['eq', 'n', 'dorsal', 'min', 'pts', 't2m', 't2a', 't3m', 't3a', 'tlm', 'tla', 'ro', 'rd', 'ast', 'rec', 'perd', 'tap', 'fcom', 'frec', 'val']
