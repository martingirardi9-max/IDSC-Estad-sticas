"""
IDSC Oliva - LNB Scraper v11
365scores API — Fase regular Liga Nacional 2026/27

Qué hace:
  - Descarga la tabla de posiciones, los resultados de IDSC y el próximo partido.
  - Escribe TODO en un único bloque JSON del index.html:
        <!-- S27-AUTO-START --> <script id="s27-auto" ...>{...}</script> <!-- S27-AUTO-END -->
    La página 26/27 lo lee y dibuja inicio, tabla y resultados.
  - No toca ninguna otra parte del HTML: la temporada 2025/26 queda congelada como archivo.

Protecciones:
  - Si la API falla o devuelve la tabla vacía, se conservan los datos anteriores.
  - Si la API devuelve MENOS partidos jugados para IDSC que lo guardado, no pisa la tabla.
  - Los resultados se acumulan por id de partido (el endpoint de resultados solo trae los últimos).
  - Solo considera partidos desde SEASON_START (evita mezclar con 2025/26).
  - Parciales por cuarto: los intenta leer del detalle de cada partido. Solo se guardan
    si la suma de los cuartos coincide EXACTO con el resultado final.
  - La posición en la tabla la calcula el dashboard (por % de victorias, como la LNB):
    el campo "position" de 365scores no sigue ese criterio.

Uso local de prueba:  python scraper_lnb.py --dry-run   (no escribe el archivo)
"""
import json
import re
import sys
from datetime import datetime, timezone, timedelta

import requests

SEASON_LABEL  = '2026/27'
SEASON_START  = '2026-09-01'     # fecha ISO mínima de partidos de esta temporada
COMPETITION   = 403              # Liga Nacional en 365scores
IDSC_ID       = 72002            # competitor id de Independiente de Oliva
IDSC_KEYWORDS = ['independiente', 'oliva', 'idsc']
HTML_PATH     = 'index.html'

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
    print(f'  GET {url.split("/web/")[1][:60]}... HTTP {r.status_code}')
    r.raise_for_status()
    return r.json()


# ── Descargas ─────────────────────────────────────────────────────────────────

def get_standings():
    try:
        data = get_json(f'{BASE}/standings/?{COMMON}&competitions={COMPETITION}')
        rows = data['standings'][0]['rows']
        out = []
        for row in rows:
            out.append({
                'pos':  int(row.get('position', 0) or 0),
                'team': row.get('competitor', {}).get('name', '?'),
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


def get_idsc_games():
    """Devuelve (resultados_terminados, proximo_partido) de IDSC en la temporada."""
    games, seen = [], set()
    urls = [(f'{BASE}/games/results/?{COMMON}&competitions={COMPETITION}&competitors={IDSC_ID}', True),
            (f'{BASE}/games/current/?{COMMON}&competitions={COMPETITION}&competitors={IDSC_ID}', False),
            (f'{BASE}/games/current/?{COMMON}&competitions={COMPETITION}', False)]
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

    now = datetime.now(timezone.utc)
    results, upcoming = [], []
    for g in games:
        home, away = g.get('homeCompetitor', {}), g.get('awayCompetitor', {})
        hn, an = home.get('name', ''), away.get('name', '')
        if not (is_idsc(hn) or is_idsc(an)):
            continue
        start = g.get('startTime', '') or ''
        if start[:10] < SEASON_START:
            continue
        local = is_idsc(hn)
        me, rv = (home, away) if local else (away, home)
        status, group = g.get('statusId', 0), g.get('statusGroup', 0)
        s_me, s_rv = score(me), score(rv)
        has_score = s_me >= 0 and s_rv >= 0 and (s_me + s_rv) > 0
        dt = to_ar(start)
        hours_ago = (now - dt).total_seconds() / 3600 if dt else 0
        # Terminado: 365 lo marca como finalizado (statusGroup 4 / statusId 5), o
        # no está en vivo y empezó hace más de 2,5 h (resultados) / 4 h (otros endpoints).
        explicit = group == 4 or status == 5
        finished = has_score and (explicit or (group != 3 and hours_ago > 2.5 and (g['_from_results'] or hours_ago > 4)))
        print(f'    IDSC vs {rv.get("name", "?")} {start[:10]} statusId={status} statusGroup={group} '
              f'{s_me}-{s_rv} -> {"terminado" if finished else "pendiente"}')
        if finished:
            results.append({
                'id': g.get('id'), 'date': start, 'fecha': fecha_corta(start),
                'rival': rv.get('name', '?'), 'local': local,
                'idsc': s_me, 'rival_pts': s_rv,
            })
        elif hours_ago < 3:
            upcoming.append({'date': start, 'rival': rv.get('name', '?'), 'local': local,
                             'fecha': fecha_corta(start, with_time=True)})
    upcoming.sort(key=lambda x: x['date'])
    return results, (upcoming[0] if upcoming else None)


def parse_quarters(game, local):
    """Devuelve [[idsc, rival], ...] por período (Q1..Q4 y alargues) o None."""
    stages = game.get('stages') or []
    out = []
    for st in stages:
        name = f"{st.get('name', '')} {st.get('shortName', '')}".lower()
        if not any(k in name for k in ('quarter', 'cuarto', 'q1', 'q2', 'q3', 'q4', '1q', '2q', '3q', '4q', 'ot', 'overtime', 'prórroga', 'suplementario')):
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


def add_quarters(results, prev_results, max_calls=12):
    """Completa 'cuartos' en los resultados que no los tengan (validando contra el final)."""
    prev_q = {r['id']: r.get('cuartos') for r in prev_results or [] if r.get('cuartos')}
    calls = 0
    for r in results:
        if r.get('cuartos'):
            continue
        if prev_q.get(r['id']):
            r['cuartos'] = prev_q[r['id']]
            continue
        if calls >= max_calls:
            break
        calls += 1
        try:
            g = get_json(f'{BASE}/game/?{COMMON}&gameId={r["id"]}').get('game', {})
            q = parse_quarters(g, r['local'])
            if q and sum(x[0] for x in q) == r['idsc'] and sum(x[1] for x in q) == r['rival_pts']:
                r['cuartos'] = q
                print(f'  Cuartos vs {r["rival"]}: {q}')
            else:
                print(f'  Cuartos vs {r["rival"]}: no disponibles o no cierran con el final')
        except Exception as e:
            print(f'  ⚠️  Cuartos error ({r["rival"]}): {e}')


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

    # Tabla: no retroceder si la API trae menos PJ de IDSC que lo guardado
    if standings:
        def idsc_pj(st):
            return next((r['pj'] for r in st if is_idsc(r['team'])), 0)
        if idsc_pj(standings) >= idsc_pj(prev.get('standings') or []):
            out['standings'] = standings
        else:
            print('  ⚠️  La API trae menos PJ de IDSC que lo guardado: se conserva la tabla anterior')

    # Resultados: acumular por id
    by_id = {r['id']: r for r in (prev.get('results') or []) if r.get('id') is not None}
    for r in results:
        by_id[r['id']] = r
    out['results'] = sorted(by_id.values(), key=lambda r: r.get('date', ''))

    # Próximo partido: si no se encontró, se limpia solo si ya pasó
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


def main(dry_run=False):
    print(f'🏀 IDSC Oliva - LNB Scraper v11 ({SEASON_LABEL}) - {datetime.now(AR_TZ):%d/%m/%Y %H:%M}')
    print('─' * 50)
    with open(HTML_PATH, encoding='utf-8') as f:
        content = f.read()
    prev = read_block(content)

    print('Tabla de posiciones...')
    standings = get_standings()
    print(f'  {len(standings)} equipos' if standings else '  sin datos (se conserva la anterior)')

    print('Partidos de IDSC...')
    results, nxt = get_idsc_games()
    print(f'  {len(results)} resultados nuevos/actualizados')
    print(f'  Próximo: {nxt["rival"]} ({"L" if nxt["local"] else "V"}) {nxt["fecha"]}' if nxt else '  Próximo: no encontrado')

    add_quarters(results, prev.get('results'))
    data = merge(prev, standings, results, nxt)
    me = next((r for r in data.get('standings') or [] if is_idsc(r['team'])), None)
    if me:
        print(f'  IDSC: {me["pos"]}° · {me["pg"]}-{me["pp"]} · {me["pf"]}-{me["pc"]}')

    new_content = write_block(content, data)
    if dry_run:
        print('— dry run: no se escribe el archivo —')
        return data
    with open(HTML_PATH, 'w', encoding='utf-8') as f:
        f.write(new_content)
    print('✅ index.html actualizado (solo bloque S27-AUTO)')
    return data


if __name__ == '__main__':
    main(dry_run='--dry-run' in sys.argv)
