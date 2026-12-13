"""
IDSC Oliva - LNB Scraper v15
365scores API — Fase regular Liga Nacional 2026/27

Qué hace (dos veces por día, desde GitHub Actions):
  - Tabla de posiciones, resultados de IDSC (con parciales por cuarto) y próximo partido.
  - PRÓXIMO RIVAL: sus resultados de la temporada (con parciales), local/visitante
    e historial contra IDSC. Alimenta la página "Próximo rival" del dashboard.
  - PROYECCIONES: guarda la proyección de cada partido ANTES de jugarse, para que
    después el dashboard muestre si el modelo acertó.
  - PARTIDOS DE LA LIGA (laliganacional.com.ar): planilla, play-by-play, cuartos y quintetos
    de IDSC. El robot encuentra SOLO los links en el fixture de la liga y carga cada partido
    terminado. Respaldo manual: pegar el link en "Run workflow", agregarlo a partidos.txt o
    subir la página guardada (.html) al repo. Ver lnb_partido.py.
  - TODA LA LIGA: lee la planilla de cada partido jugado de la temporada (cualquier equipo),
    guarda el detalle en liga_2627.json y escribe en el dashboard los totales por jugador y
    por equipo (bloque S27-LIGA): informe del rival con sus jugadores y Scouting 26/27.
  Lo de 365scores se escribe en este bloque JSON del index.html:
        <!-- S27-AUTO-START --> <script id="s27-auto" ...>{...}</script> <!-- S27-AUTO-END -->
  No toca ninguna otra parte del HTML: la temporada 2025/26 queda congelada.

Protecciones:
  - Si la API falla o devuelve datos vacíos, se conservan los datos anteriores.
  - Si la API trae MENOS partidos jugados para IDSC que lo guardado, no pisa la tabla.
  - Los resultados se acumulan por id de partido.
  - Parciales por cuarto: solo se guardan si suman EXACTO el resultado final.
  - Un partido cuenta como terminado si 365 lo marca así, o si no está en vivo y empezó
    hace más de 2,5 h (resultados) / 4 h (otros endpoints).
  - La proyección de un partido se congela al empezar: nunca se recalcula después.
  - La posición la calcula el dashboard (por % de victorias, como la LNB).

Uso local de prueba:  python scraper_lnb.py --dry-run   (no escribe el archivo)
"""
import glob
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

SEASON_LABEL  = '2026/27'
SEASON_START  = '2026-09-01'     # partidos de esta temporada
H2H_START     = '2025-09-01'     # historial vs IDSC: esta temporada y la anterior
COMPETITION   = 403              # Liga Nacional en 365scores
IDSC_ID       = 72002            # competitor id de Independiente de Oliva
IDSC_KEYWORDS = ['independiente', 'oliva', 'idsc']
HTML_PATH     = 'index.html'

# Modelo de proyección (mismo que el dashboard)
W_SEASON, W_LAST5 = 0.7, 0.3
HOME_ADJ = 1.75                  # por equipo: 3,5 pts de diferencia
SD_MARGIN = 11.5

AR_TZ = timezone(timedelta(hours=-3))
BASE  = 'https://webws.365scores.com/web'
COMMON = 'appTypeId=5&langId=1&timezoneName=America/Argentina/Buenos_Aires&userCountryId=7'
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Origin': 'https://www.365scores.com',
    'Referer': 'https://www.365scores.com/en/basketball/league/liga-nacional-403/standings',
}
LIGA_PATH = 'liga_2627.json'
LIGA_MAX_POR_CORRIDA = 150
LIGA_BLOCK_RE = re.compile(r'(<!-- S27-LIGA-START -->)(.*?)(<!-- S27-LIGA-END -->)', re.S)
INF_PATH = 'informes_2627.json'
INF_BLOCK_RE = re.compile(r'(<!-- S27-INF-START -->)(.*?)(<!-- S27-INF-END -->)', re.S)
LNB_BLOCK_RE = re.compile(r'(<!-- S27-LNB-START -->)(.*?)(<!-- S27-LNB-END -->)', re.S)
LNB_JSON_RE  = re.compile(r'<script id="s27-lnb" type="application/json">(.*?)</script>', re.S)
BLOCK_RE = re.compile(r'(<!-- S27-AUTO-START -->)(.*?)(<!-- S27-AUTO-END -->)', re.S)
JSON_RE  = re.compile(r'<script id="s27-auto" type="application/json">(.*?)</script>', re.S)


# ── Utilidades ────────────────────────────────────────────────────────────────

def is_idsc(name):
    n = (name or '').lower()
    return any(k in n for k in IDSC_KEYWORDS)


def to_ar(iso):
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(AR_TZ)
    except Exception:
        return None


def fecha_corta(iso, with_time=False):
    dt = to_ar(iso)
    if not dt:
        return ''
    dias = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']
    txt = f'{dias[dt.weekday()]} {dt.strftime("%d/%m")}'
    return f'{txt} · {dt.strftime("%H:%M")} hs' if with_time else txt


def score(c):
    try:
        v = float(c.get('score', -1))
        return int(v) if v >= 0 else -1
    except (TypeError, ValueError):
        return -1


def get_json(url):
    r = requests.get(url, headers=HEADERS, timeout=20)
    print(f'  GET {url.split("/web/")[1][:70]}... HTTP {r.status_code}')
    r.raise_for_status()
    return r.json()


# ── Descargas ─────────────────────────────────────────────────────────────────

def get_standings():
    try:
        data = get_json(f'{BASE}/standings/?{COMMON}&competitions={COMPETITION}')
        rows = data['standings'][0]['rows']
        out = []
        for row in rows:
            comp = row.get('competitor', {}) or {}
            out.append({
                'pos':  int(row.get('position', 0) or 0),
                'team': comp.get('name', '?'),
                'id':   comp.get('id'),
                'pj':   int(row.get('gamePlayed', 0) or 0),
                'pg':   int(row.get('gamesWon', 0) or 0),
                'pp':   int(row.get('gamesLost', 0) or 0),
                'pf':   int(float(row.get('for', 0) or 0)),
                'pc':   int(float(row.get('against', 0) or 0)),
            })
        return out or None
    except Exception as e:
        print(f'  ⚠️  Standings error: {e}')
        return None


def fetch_games(competitor_id, league_current=False):
    """Partidos de un equipo (resultados + actuales). Marca de qué endpoint vino cada uno."""
    urls = [(f'{BASE}/games/results/?{COMMON}&competitions={COMPETITION}&competitors={competitor_id}', True),
            (f'{BASE}/games/current/?{COMMON}&competitions={COMPETITION}&competitors={competitor_id}', False)]
    if league_current:
        urls.append((f'{BASE}/games/current/?{COMMON}&competitions={COMPETITION}', False))
    games, seen = [], set()
    for url, from_results in urls:
        try:
            got = get_json(url).get('games', [])
            print(f'    {len(got)} partidos en la respuesta')
            for g in got:
                if g.get('id') not in seen:
                    seen.add(g.get('id'))
                    g['_from_results'] = from_results
                    games.append(g)
        except Exception as e:
            print(f'  ⚠️  Games error: {e}')
    return games


def game_view(g, is_team, now=None):
    """Vista de un partido desde el punto de vista de un equipo, o None si no lo juega."""
    now = now or datetime.now(timezone.utc)
    home, away = g.get('homeCompetitor', {}) or {}, g.get('awayCompetitor', {}) or {}
    if is_team(home):
        local, me, rv = True, home, away
    elif is_team(away):
        local, me, rv = False, away, home
    else:
        return None
    start = g.get('startTime', '') or ''
    status, group = g.get('statusId', 0), g.get('statusGroup', 0)
    s_me, s_rv = score(me), score(rv)
    has_score = s_me >= 0 and s_rv >= 0 and (s_me + s_rv) > 0
    dt = to_ar(start)
    hours_ago = (now - dt).total_seconds() / 3600 if dt else 0
    explicit = group == 4 or status == 5
    finished = has_score and (explicit or (group != 3 and hours_ago > 2.5 and (g.get('_from_results') or hours_ago > 4)))
    return {
        'id': g.get('id'), 'date': start, 'fecha': fecha_corta(start),
        'rival': rv.get('name', '?'), 'rival_id': rv.get('id'), 'local': local,
        'pts': s_me, 'opp': s_rv, 'finished': finished,
        'upcoming': (not finished) and hours_ago < 3, 'status': status, 'group': group,
    }


def get_idsc_games():
    """Devuelve (resultados_terminados, proximo_partido) de IDSC en la temporada."""
    is_me = lambda c: c.get('id') == IDSC_ID or is_idsc(c.get('name', ''))
    results, upcoming = [], []
    for g in fetch_games(IDSC_ID, league_current=True):
        v = game_view(g, is_me)
        if not v or v['date'][:10] < SEASON_START:
            continue
        print(f'    IDSC vs {v["rival"]} {v["date"][:10]} statusId={v["status"]} statusGroup={v["group"]} '
              f'{v["pts"]}-{v["opp"]} -> {"terminado" if v["finished"] else "pendiente"}')
        if v['finished']:
            results.append({'id': v['id'], 'date': v['date'], 'fecha': v['fecha'], 'rival': v['rival'],
                            'rival_id': v['rival_id'], 'local': v['local'], 'idsc': v['pts'], 'rival_pts': v['opp']})
        elif v['upcoming']:
            upcoming.append({'id': v['id'], 'date': v['date'], 'rival': v['rival'], 'rival_id': v['rival_id'],
                             'local': v['local'], 'fecha': fecha_corta(v['date'], with_time=True)})
    upcoming.sort(key=lambda x: x['date'])
    return results, (upcoming[0] if upcoming else None)


def parse_quarters(game, local):
    """Devuelve [[equipo, rival], ...] por período (Q1..Q4 y alargues) o None."""
    out = []
    for st in game.get('stages') or []:
        name = f"{st.get('name', '')} {st.get('shortName', '')}".lower()
        if not any(k in name for k in ('quarter', 'cuarto', 'q1', 'q2', 'q3', 'q4', '1q', '2q', '3q', '4q',
                                        'ot', 'overtime', 'prórroga', 'suplementario')):
            continue
        if any(k in name for k in ('half', 'mitad', 'total', 'final')):
            continue
        h, a = st.get('homeCompetitorScore'), st.get('awayCompetitorScore')
        try:
            h, a = int(float(h)), int(float(a))
        except (TypeError, ValueError):
            continue
        if h < 0 or a < 0:
            continue
        out.append([h, a] if local else [a, h])
    return out if len(out) >= 4 else None


def add_quarters(items, cache, pts_key, opp_key, max_calls=16, label=''):
    """Completa 'cuartos' (validados contra el final). cache: {id: cuartos} de corridas previas."""
    calls = 0
    for r in items:
        if r.get('cuartos'):
            continue
        if cache.get(r['id']):
            r['cuartos'] = cache[r['id']]
            continue
        if calls >= max_calls:
            break
        calls += 1
        try:
            g = get_json(f'{BASE}/game/?{COMMON}&gameId={r["id"]}').get('game', {})
            q = parse_quarters(g, r['local'])
            if q and sum(x[0] for x in q) == r[pts_key] and sum(x[1] for x in q) == r[opp_key]:
                r['cuartos'] = q
                print(f'  Cuartos {label} vs {r["rival"]}: {q}')
            else:
                print(f'  Cuartos {label} vs {r["rival"]}: no disponibles o no cierran con el final')
        except Exception as e:
            print(f'  ⚠️  Cuartos error ({r["rival"]}): {e}')


def find_rival_id(nxt, standings):
    if nxt.get('rival_id'):
        return nxt['rival_id']
    name = (nxt.get('rival') or '').lower()
    for s in standings or []:
        if s.get('id') and s['team'].lower() == name:
            return s['id']
    return None


def get_rival(nxt, standings, prev_rival):
    """Temporada del próximo rival + historial vs IDSC."""
    rid = find_rival_id(nxt, standings)
    if not rid:
        print('  ⚠️  No se pudo identificar el id del rival')
        return prev_rival if prev_rival and prev_rival.get('name') == nxt.get('rival') else None
    is_rival = lambda c: c.get('id') == rid
    games, h2h = [], []
    for g in fetch_games(rid):
        v = game_view(g, is_rival)
        if not v or not v['finished'] or v['date'][:10] < H2H_START:
            continue
        item = {'id': v['id'], 'date': v['date'], 'fecha': v['fecha'], 'rival': v['rival'],
                'local': v['local'], 'pts': v['pts'], 'opp': v['opp']}
        if is_idsc(v['rival']) or v['rival_id'] == IDSC_ID:
            h2h.append(dict(item, temporada='2026/27' if v['date'][:10] >= SEASON_START else '2025/26'))
        if v['date'][:10] >= SEASON_START:
            games.append(item)
    games.sort(key=lambda x: x['date'])
    h2h.sort(key=lambda x: x['date'])
    if not games and prev_rival and prev_rival.get('id') == rid:
        print('  ⚠️  Sin partidos del rival en la respuesta: se conservan los anteriores')
        return prev_rival
    cache = {}
    if prev_rival and prev_rival.get('id') == rid:
        cache = {x['id']: x.get('cuartos') for x in prev_rival.get('games', []) if x.get('cuartos')}
    add_quarters(games, cache, 'pts', 'opp', label='rival')
    print(f'  Rival {nxt.get("rival")}: {len(games)} partidos en la temporada, {len(h2h)} vs IDSC')
    return {'id': rid, 'name': nxt.get('rival'), 'games': games, 'h2h': h2h,
            'updated': datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M')}


# ── Proyección (mismo modelo que el dashboard) ────────────────────────────────

def project(nxt, standings, results):
    me = next((s for s in standings or [] if is_idsc(s['team'])), None)
    rid = nxt.get('rival_id')
    rv = next((s for s in standings or [] if (rid and s.get('id') == rid) or s['team'] == nxt.get('rival')), None)
    if not me or not rv or not me['pj'] or not rv['pj']:
        return None
    last = sorted(results, key=lambda r: r['date'])[-5:]
    s_pf, s_pc = me['pf'] / me['pj'], me['pc'] / me['pj']
    l_pf = sum(r['idsc'] for r in last) / len(last) if last else s_pf
    l_pc = sum(r['rival_pts'] for r in last) / len(last) if last else s_pc
    off_i, def_i = W_SEASON * s_pf + W_LAST5 * l_pf, W_SEASON * s_pc + W_LAST5 * l_pc
    off_r, def_r = rv['pf'] / rv['pj'], rv['pc'] / rv['pj']
    h = HOME_ADJ if nxt['local'] else -HOME_ADJ
    e_i, e_r = (off_i + def_r) / 2 + h, (off_r + def_i) / 2 - h
    p = 0.5 * (1 + math.erf((e_i - e_r) / SD_MARGIN / math.sqrt(2)))
    return {'pts_idsc': round(e_i, 1), 'pts_rival': round(e_r, 1), 'p': round(p, 3)}


def update_projections(prev_proj, nxt, standings, results):
    """Guarda/actualiza la proyección del próximo partido mientras no haya empezado."""
    proj = dict(prev_proj or {})
    if nxt and nxt.get('id') is not None:
        dt = to_ar(nxt['date'])
        started = dt and datetime.now(timezone.utc) >= dt
        key = str(nxt['id'])
        if not started:
            pr = project(nxt, standings, results)
            if pr:
                proj[key] = dict(pr, date=nxt['date'], rival=nxt['rival'], local=nxt['local'],
                                 calculada=datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M'))
                print(f'  Proyección vs {nxt["rival"]}: {pr["pts_idsc"]}-{pr["pts_rival"]} ({pr["p"] * 100:.0f}%)')
        elif key in proj:
            print(f'  Proyección vs {nxt["rival"]} congelada (el partido ya empezó)')
    return proj


# ── HTML ──────────────────────────────────────────────────────────────────────

def read_block(content):
    m = JSON_RE.search(content)
    if not m:
        return {}
    try:
        return json.loads(m.group(1).replace('<\\/', '</'))
    except Exception as e:
        print(f'  ⚠️  JSON previo ilegible ({e}); se regenera')
        return {}


def merge(prev, standings, results, nxt):
    out = dict(prev)
    out['season'] = SEASON_LABEL
    if standings:
        def idsc_pj(st):
            return next((r['pj'] for r in st if is_idsc(r['team'])), 0)
        if idsc_pj(standings) >= idsc_pj(prev.get('standings') or []):
            out['standings'] = standings
        else:
            print('  ⚠️  La API trae menos PJ de IDSC que lo guardado: se conserva la tabla anterior')
    by_id = {r['id']: r for r in (prev.get('results') or []) if r.get('id') is not None}
    for r in results:
        by_id[r['id']] = r
    out['results'] = sorted(by_id.values(), key=lambda r: r.get('date', ''))
    if nxt:
        out['next'] = nxt
    else:
        old = prev.get('next')
        dt = to_ar(old['date']) if old and old.get('date') else None
        if not dt or (datetime.now(timezone.utc) - dt).total_seconds() > 3 * 3600:
            out['next'] = None
    out['updated'] = datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M')
    return out


def write_block(content, data):
    payload = json.dumps(data, ensure_ascii=False).replace('</', '<\\/')
    new_inner = f'<script id="s27-auto" type="application/json">{payload}</script>'
    if not BLOCK_RE.search(content):
        raise SystemExit('❌ No encontré los marcadores S27-AUTO en el HTML. No se modifica nada.')
    return BLOCK_RE.sub(lambda m: m.group(1) + new_inner + m.group(3), content, count=1)


# ── Partidos de la web de la liga ─────────────────────────────────────────────

LNB_BASE = 'https://www.laliganacional.com.ar'


_FIXTURE_CACHE = {}


def lnb_jugados(LNB):
    """Links de TODOS los partidos ya jugados de la temporada (fixture de la liga). Se descarga una vez."""
    if 'jugados' in _FIXTURE_CACHE:
        return _FIXTURE_CACHE['jugados']
    hoy = datetime.now(AR_TZ).strftime('%Y-%m-%d')
    url = f'{LNB_BASE}/laliga/fixture?handler=ProximosPartidos&fechaInicio={SEASON_START}&fechaFin={hoy}'
    try:
        page = LNB.descargar(url)
    except Exception as e:
        print(f'  ⚠️  No pude leer el fixture de la liga ({e})')
        _FIXTURE_CACHE['jugados'] = []
        return []
    out = []
    for row in re.findall(r'<tr class="fila-tabla-calendarios.*?</tr>', page, re.S):
        m = re.search(r'href="(/laliga/partido/[^"]+)"', row)
        if not m:
            continue
        sc = [int(x) for x in re.findall(r'<td class="resultados">\s*<strong>\s*(\d+)\s*</strong>', row)]
        if len(sc) == 2 and sum(sc) > 0:          # 0-0 = todavía no se jugó
            u = LNB_BASE + m.group(1)
            out.append(u)
            # el link de la liga cambia en cada consulta: la clave estable es equipos + resultado
            _FIXTURE_CACHE.setdefault('keys', {})[u] = liga_key(u, sc[0], sc[1])
    out = list(dict.fromkeys(out))
    print(f'  Fixture de la liga: {len(out)} partidos jugados en la temporada')
    _FIXTURE_CACHE['jugados'] = out
    return out


def liga_key(url, a, b):
    a, b = sorted([int(a), int(b)])   # orden fijo: no depende de cómo la liga ordene el resultado
    return f"{url.rstrip('/').rsplit('/', 1)[-1]}|{a}-{b}"


def lnb_discover(LNB):
    """Links de los partidos YA JUGADOS de IDSC (no hace falta pegarlos)."""
    out = [u for u in lnb_jugados(LNB) if 'independiente-o' in u]
    print(f'  De IDSC: {len(out)}')
    return out


# ── Toda la liga: totales por jugador y por equipo ────────────────────────────

def liga_update(content):
    m = LIGA_BLOCK_RE.search(content)
    if not m:
        print('  ⚠️  El HTML no tiene el bloque S27-LIGA: se omite la base de la liga')
        return content
    try:
        import lnb_partido as LNB
    except ImportError:
        return content
    try:
        base = json.load(open(LIGA_PATH, encoding='utf-8'))
    except Exception:
        base = {}
    partidos, fallos = base.setdefault('partidos', {}), base.setdefault('fallos', {})
    # v17: claves estables (el link cambia en cada consulta y antes se duplicaban partidos)
    limpio, cambio = {}, False
    for k, g in partidos.items():
        if k.startswith('http'):
            cambio = True
            nk = liga_key(k, g['local']['pts'], g['visitante']['pts'])
            g.setdefault('url', k)
        else:
            nk = k
        if nk not in limpio:
            limpio[nk] = g
        else:
            cambio = True
    if cambio:
        print(f'  Base de la liga depurada: {len(partidos)} → {len(limpio)} partidos (se quitaron duplicados)')
        partidos.clear(); partidos.update(limpio)
        fallos.clear()
    jug = lnb_jugados(LNB)
    keys = _FIXTURE_CACHE.get('keys', {})
    nuevos = [u for u in jug if keys.get(u, u) not in partidos and fallos.get(keys.get(u, u), {}).get('n', 0) < 3]
    print(f'  Partidos de la liga nuevos para leer: {len(nuevos)} (máx. {LIGA_MAX_POR_CORRIDA} por corrida)')
    leidos = 0
    for u in nuevos[:LIGA_MAX_POR_CORRIDA]:
        try:
            g = LNB.analizar_generico(LNB.descargar(u))
            g['url'] = u
            partidos[keys.get(u, u)] = g
            fallos.pop(keys.get(u, u), None)
            leidos += 1
        except Exception as e:
            f = fallos.setdefault(keys.get(u, u), {'n': 0})
            f['n'] += 1
            f['error'] = str(e)[:200]
            print(f'  ❌ {u.split("/")[-1]}: {e}')
        time.sleep(0.3)
    if leidos or cambio:
        json.dump(base, open(LIGA_PATH, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
        print(f'  ✅ {leidos} partidos nuevos de la liga ({len(partidos)} en total)')
    agg = liga_aggregate(partidos, LNB.COLS)
    payload = json.dumps(agg, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    return LIGA_BLOCK_RE.sub(lambda mm: mm.group(1) + f'<script id="s27-liga" type="application/json">{payload}</script>' + mm.group(3), content, count=1)


STAT_KEYS = ['min', 'pts', 't2m', 't2a', 't3m', 't3a', 'tlm', 'tla', 'ro', 'rd', 'ast', 'rec', 'perd', 'tap', 'fcom', 'frec', 'val']


def liga_aggregate(partidos, cols):
    idx = {c: i for i, c in enumerate(cols)}
    equipos, jug = {}, {}
    vistos = set()
    for url, g in sorted(partidos.items(), key=lambda kv: kv[1].get('fecha') or ''):
        firma = (g.get('fecha'), g['local'].get('id'), g['visitante'].get('id'), g['local'].get('pts'), g['visitante'].get('pts'))
        if firma in vistos:
            continue
        vistos.add(firma)
        tot = {}
        for row in g['jugadores']:
            eq = row[idx['eq']]
            t = tot.setdefault(eq, {k: 0 for k in STAT_KEYS})
            for k in STAT_KEYS:
                t[k] += row[idx[k]]
            key = f'{eq}|{row[idx["n"]]}'
            p = jug.setdefault(key, {'eq': eq, 'n': row[idx['n']], 'tot': {k: 0 for k in STAT_KEYS}, 'pj': 0, 'juegos': []})
            if row[idx['min']] > 0:
                p['pj'] += 1
                for k in STAT_KEYS:
                    p['tot'][k] += row[idx[k]]
                p['juegos'].append([row[idx['min']], row[idx['pts']], row[idx['ro']] + row[idx['rd']], row[idx['ast']]])
        for side, other in (('local', 'visitante'), ('visitante', 'local')):
            e, o = g[side], g[other]
            t = equipos.setdefault(e['id'], {'nombre': e['nombre'], 'pj': 0, 'pg': 0, 'pf': 0, 'pc': 0,
                                             'tot': {k: 0 for k in STAT_KEYS}, 'opp': {k: 0 for k in STAT_KEYS}})
            t['pj'] += 1
            t['pg'] += 1 if e['pts'] > o['pts'] else 0
            t['pf'] += e['pts']
            t['pc'] += o['pts']
            for k in STAT_KEYS:
                t['tot'][k] += tot.get(e['id'], {}).get(k, 0)
                t['opp'][k] += tot.get(o['id'], {}).get(k, 0)
    r2 = lambda v: round(v, 1) if isinstance(v, float) else v
    jugadores = []
    for p in jug.values():
        if not p['pj']:
            continue
        u3 = p['juegos'][-3:]
        jugadores.append([p['eq'], p['n'], p['pj']] + [r2(p['tot'][k]) for k in STAT_KEYS] +
                         [len(u3), r2(sum(x[0] for x in u3)), sum(x[1] for x in u3), sum(x[2] for x in u3), sum(x[3] for x in u3)])
    for e in equipos.values():
        e['tot'] = {k: r2(v) for k, v in e['tot'].items()}
        e['opp'] = {k: r2(v) for k, v in e['opp'].items()}
    return {'updated': datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M'), 'partidos': len(partidos),
            'cols': ['eq', 'n', 'pj'] + STAT_KEYS + ['u3pj', 'u3min', 'u3pts', 'u3reb', 'u3ast'],
            'equipos': {str(k): v for k, v in equipos.items()}, 'jugadores': jugadores}



# ── Informes pre-partido archivados (v16) ─────────────────────────────────────
# Antes de cada partido se guarda una "foto" del informe del rival en informes_2627.json.
# Se actualiza en cada corrida hasta que empieza el partido; después queda congelada.

TEAMS = [('independiente', ['independiente', 'oliva']), ('quimsa', ['quimsa']), ('penarol', ['penarol']),
         ('instituto', ['instituto']), ('gimnasia', ['gimnasia']), ('atenas', ['atenas']), ('boca', ['boca']),
         ('obera', ['obera']), ('olimpico', ['olimpico']), ('argentino', ['argentino', 'junin']),
         ('platense', ['platense']), ('racing', ['racing', 'chivilcoy']),
         ('launion', ['union fsa', 'union de formosa', 'la union']), ('lanus', ['lanus']),
         ('sanmartin', ['san martin']), ('ferro', ['ferro']), ('regatas', ['regatas']), ('sanlorenzo', ['san lorenzo'])]


def team_key(name):
    import unicodedata
    n = ''.join(c for c in unicodedata.normalize('NFD', str(name or '').lower()) if unicodedata.category(c) != 'Mn')
    for k, subs in TEAMS:
        if any(x in n for x in subs):
            return k
    return n


def ranks(standings):
    st = [dict(r) for r in standings or []]
    for r in st:
        r['pct'] = r['pg'] / r['pj'] if r.get('pj') else 0
    st.sort(key=lambda r: (-r['pct'], -(r['pf'] - r['pc']), -r['pf']))
    return {team_key(r['team']): dict(rank=i + 1, pj=r['pj'], pg=r['pg'], pp=r['pp'], pf=r['pf'], pc=r['pc'])
            for i, r in enumerate(st)}


def rival_liga(content, rkey):
    m = LIGA_BLOCK_RE.search(content or '')
    if not m:
        return None, []
    try:
        js = re.search(r'>(\{.*\})<', m.group(2), re.S).group(1).replace('<\\/', '</')
        L = json.loads(js)
    except Exception:
        return None, []
    eid = next((k for k, e in (L.get('equipos') or {}).items() if team_key(e.get('nombre')) == rkey), None)
    if not eid:
        return None, []
    e = L['equipos'][eid]
    g = e['pj'] or 1
    T, O = e['tot'], e['opp']
    pct = lambda a, b: round(a / b * 100, 1) if b else None
    equipo = {'pj': e['pj'], 'pts': round(e['pf'] / g, 1), 'pts_rec': round(e['pc'] / g, 1),
              't3a': round(T['t3a'] / g, 1), 't3p': pct(T['t3m'], T['t3a']),
              'reb': round((T['ro'] + T['rd']) / g, 1), 'ro': round(T['ro'] / g, 1), 'ast': round(T['ast'] / g, 1),
              'perd': round(T['perd'] / g, 1), 'rec': round(T['rec'] / g, 1), 'tla': round(T['tla'] / g, 1),
              'opp_t3p': pct(O['t3m'], O['t3a'])}
    ix = {c: i for i, c in enumerate(L.get('cols') or [])}
    jug = []
    for r in L.get('jugadores') or []:
        if str(r[ix['eq']]) != str(eid) or r[ix['min']] < 50:
            continue
        v = lambda k: r[ix[k]]
        pj = v('pj') or 1
        ip = (v('pts') + v('ast') * 1.3 + v('ro') * 1.3 + v('rd') * 1.1 + v('rec') * 1.4 + v('tap') * 1.3
              - v('perd') * 1.3 + v('frec') * 0.7 - v('fcom') * 0.6) / v('min') * 10
        u3 = (v('u3pts') / v('u3pj')) if v('u3pj') else None
        jug.append({'n': v('n'), 'pj': v('pj'), 'min': round(v('min') / pj, 1), 'pts': round(v('pts') / pj, 1),
                    'reb': round((v('ro') + v('rd')) / pj, 1), 'ast': round(v('ast') / pj, 1),
                    't3': f"{round(v('t3m') / pj, 1)}/{round(v('t3a') / pj, 1)}", 'ip10': round(ip, 1),
                    'u3pts': round(u3, 1) if u3 is not None else None})
    jug.sort(key=lambda x: -x['min'] * x['pj'])
    return equipo, jug[:8]


def update_informes(content, data):
    try:
        inf = json.load(open(INF_PATH, encoding='utf-8'))
    except Exception:
        inf = {}
    nxt, R = data.get('next'), data.get('rival')
    if nxt and nxt.get('id') is not None:
        key = str(nxt['id'])
        dt = to_ar(nxt['date'])
        if dt and datetime.now(timezone.utc) < dt:
            rk = team_key(nxt.get('rival'))
            rk_tab = ranks(data.get('standings'))
            equipo, jug = rival_liga(content, rk)
            R_ok = R if R and team_key(R.get('name')) == rk else None
            old = inf.get(key) or {}
            if not jug and old.get('jugadores'):
                equipo, jug = old.get('equipo'), old['jugadores']
            if not (R_ok or {}).get('games') and old.get('forma'):
                R_ok = {'games': old['forma'], 'h2h': old.get('h2h', [])}
            inf[key] = {'date': nxt['date'], 'fecha': nxt.get('fecha'), 'rival': nxt.get('rival'), 'local': nxt.get('local'),
                        'tomado': datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M'),
                        'tabla_rival': rk_tab.get(rk), 'tabla_idsc': rk_tab.get('independiente'),
                        'proy': (data.get('proyecciones') or {}).get(key) or old.get('proy'),
                        'forma': (R_ok or {}).get('games', []), 'h2h': (R_ok or {}).get('h2h', []),
                        'equipo': equipo, 'jugadores': jug}
            print(f'  Informe pre-partido vs {nxt.get("rival")} guardado ({len(jug)} jugadores)')
        elif key in inf:
            print(f'  Informe vs {nxt.get("rival")} congelado (el partido ya empezó)')
    json.dump(inf, open(INF_PATH, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    if not INF_BLOCK_RE.search(content):
        print('  ⚠️  El HTML no tiene el bloque S27-INF: el archivo de informes se guarda igual')
        return content
    payload = json.dumps(inf, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    return INF_BLOCK_RE.sub(lambda mm: mm.group(1) + f'<script id="s27-inf" type="application/json">{payload}</script>' + mm.group(3), content, count=1)


def lnb_sources():
    """Links (input del workflow + partidos.txt) y páginas guardadas (.html en la raíz del repo)."""
    urls = re.split(r'[\s,]+', os.environ.get('LNB_URLS', '') or '')
    if os.path.exists('partidos.txt'):
        for line in open('partidos.txt', encoding='utf-8'):
            line = line.strip()
            if line and not line.startswith('#'):
                urls.append(line)
    out = [('url', u) for u in dict.fromkeys(u for u in urls if u.startswith('http'))]
    for f in sorted(glob.glob('*.html')):
        if os.path.basename(f) != HTML_PATH:
            out.append(('archivo', f))
    return out


def process_lnb(content):
    m = LNB_JSON_RE.search(content)
    if not m:
        print('  ⚠️  El HTML no tiene el bloque S27-LNB: se omiten los partidos de la liga')
        return content
    try:
        data = json.loads(m.group(1).replace('<\\/', '</'))
    except Exception:
        data = {}
    partidos = data.setdefault('partidos', {})
    cargados = {p.get('origen') for p in partidos.values()}
    try:
        import lnb_partido as LNB
    except ImportError:
        print('  ⚠️  Falta lnb_partido.py en el repo')
        return content
    hubo = False
    fuentes = lnb_sources()
    ya = {src for kind, src in fuentes}
    fuentes += [('url', u) for u in lnb_discover(LNB) if u not in ya]
    for kind, src in fuentes:
        origen = src if kind == 'url' else 'archivo'
        if kind == 'url' and src in cargados:
            continue
        try:
            page = LNB.descargar(src) if kind == 'url' else open(src, encoding='utf-8', errors='replace').read()
            d = LNB.analizar(page)
        except Exception as e:
            print(f'  ❌ {src[:90]}: {e}')
            continue
        if d['errores']:
            print(f'  ❌ {d["fecha"]} vs {d["rival"]}: NO se carga, no pasa las validaciones: {d["errores"]}')
            continue
        key = f'{d["fecha"]}|{d["rival"]}|{"L" if d["local"] else "V"}'
        d.pop('errores', None)
        d['origen'] = origen
        d['cargado'] = datetime.now(AR_TZ).strftime('%d/%m/%Y %H:%M')
        partidos[key] = d
        hubo = True
        print(f'  ✅ {d["fecha"]} IDSC {d["idsc"]}-{d["rival_pts"]} {d["rival"]}: planilla, cuartos y {len(d["lineups"])} quintetos')
        if kind == 'archivo':   # página guardada ya procesada: se borra del repo
            try:
                subprocess.run(['git', 'rm', '-q', '--cached', src], check=False)
            except Exception:
                pass
            os.remove(src)
    if not hubo:
        print('  (sin partidos nuevos de la liga)')
        return content
    payload = json.dumps(data, ensure_ascii=False).replace('</', '<\\/')
    return LNB_BLOCK_RE.sub(lambda mm: mm.group(1) + f'<script id="s27-lnb" type="application/json">{payload}</script>' + mm.group(3), content, count=1)


def main(dry_run=False):
    print(f'🏀 IDSC Oliva - LNB Scraper v17 ({SEASON_LABEL}) - {datetime.now(AR_TZ):%d/%m/%Y %H:%M}')
    print('─' * 50)
    with open(HTML_PATH, encoding='utf-8') as f:
        content = f.read()
    prev = read_block(content)

    print('Tabla de posiciones...')
    standings = get_standings()
    print(f'  {len(standings)} equipos' if standings else '  sin datos (se conserva la anterior)')

    print('Partidos de IDSC...')
    results, nxt = get_idsc_games()
    prev_q = {r['id']: r.get('cuartos') for r in prev.get('results') or [] if r.get('cuartos')}
    add_quarters(results, prev_q, 'idsc', 'rival_pts', label='IDSC')
    print(f'  {len(results)} resultados')
    print(f'  Próximo: {nxt["rival"]} ({"L" if nxt["local"] else "V"}) {nxt["fecha"]}' if nxt else '  Próximo: no encontrado')

    data = merge(prev, standings, results, nxt)
    st_now = data.get('standings') or []

    print('Próximo rival...')
    if data.get('next'):
        try:
            data['rival'] = get_rival(data['next'], st_now, prev.get('rival'))
        except Exception as e:
            print(f'  ⚠️  Rival error: {e} (se conserva lo anterior)')
            data['rival'] = prev.get('rival')
    print('Proyecciones...')
    data['proyecciones'] = update_projections(prev.get('proyecciones'), data.get('next'), st_now, data.get('results') or [])

    me = next((r for r in st_now if is_idsc(r['team'])), None)
    if me:
        print(f'  IDSC: {me["pg"]}-{me["pp"]} · {me["pf"]}-{me["pc"]}')

    new_content = write_block(content, data)
    print('Partidos de IDSC (liga)...')
    new_content = process_lnb(new_content)
    print('Toda la liga...')
    try:
        new_content = liga_update(new_content)
    except Exception as e:
        print(f'  ⚠️  Base de la liga: {e} (se conserva lo anterior)')
    print('Informes pre-partido...')
    try:
        new_content = update_informes(new_content, data)
    except Exception as e:
        print(f'  ⚠️  Informes: {e} (se conserva lo anterior)')
    if dry_run:
        print('— dry run: no se escribe el archivo —')
        return data
    with open(HTML_PATH, 'w', encoding='utf-8') as f:
        f.write(new_content)
    print('✅ index.html actualizado (solo bloques S27-AUTO, S27-LNB, S27-LIGA y S27-INF)')
    return data


if __name__ == '__main__':
    main(dry_run='--dry-run' in sys.argv)
