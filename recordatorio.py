"""
IDSC Oliva · Recordatorio pre-partido por mail.

Lo corre GitHub Actions todos los días a la mañana (workflow recordatorio.yml).
Si MAÑANA juega IDSC, manda un mail con el resumen del informe del próximo rival y el link al dashboard.
Lee todo del index.html del repo (los datos que ya actualiza el robot).

Secretos de GitHub (Settings → Secrets and variables → Actions):
  GMAIL_USER          cuenta que envía (ej. martingirardi.9@gmail.com)
  GMAIL_APP_PASSWORD  contraseña de aplicación de esa cuenta (16 letras)
  MAIL_TO             destinatarios, separados por coma

Modo prueba (PRUEBA=1): manda el mail del próximo partido aunque no sea mañana, y SOLO a GMAIL_USER.
Uso local:  HOY=2026-12-11 python recordatorio.py --ver   (no envía: guarda recordatorio_preview.html)
"""
import html
import json
import os
import re
import smtplib
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

DASHBOARD = 'https://martingirardi9-max.github.io/IDSC-Estad-sticas/'
AR = timezone(timedelta(hours=-3))
TEAMS = [('independiente', ['independiente', 'oliva']), ('quimsa', ['quimsa']), ('penarol', ['penarol']),
         ('instituto', ['instituto']), ('gimnasia', ['gimnasia']), ('atenas', ['atenas']), ('boca', ['boca']),
         ('obera', ['obera']), ('olimpico', ['olimpico']), ('argentino', ['argentino', 'junin']), ('platense', ['platense']),
         ('racing', ['racing', 'chivilcoy']), ('launion', ['union fsa', 'union de formosa', 'la union']), ('lanus', ['lanus']),
         ('sanmartin', ['san martin']), ('ferro', ['ferro']), ('regatas', ['regatas']), ('sanlorenzo', ['san lorenzo'])]


def norm(s):
    return unicodedata.normalize('NFD', str(s or '').lower()).encode('ascii', 'ignore').decode()


def key(name):
    n = norm(name)
    for k, kws in TEAMS:
        if any(w in n for w in kws):
            return k
    return n


def block(page, bid):
    m = re.search(r'<script id="%s" type="application/json">(.*?)</script>' % bid, page, re.S)
    return json.loads(m.group(1).replace('<\\/', '</')) if m else {}


def fmt(v, d=1):
    return '—' if v is None else f'{v:.{d}f}'.replace('.', ',')


def dia_txt(iso):
    d = datetime.strptime(iso, '%Y-%m-%d')
    dias = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']
    return f'{dias[d.weekday()]} {d.strftime("%d/%m")}'


def armar(page, hoy, prueba=False):
    fx, auto, liga = block(page, 's27-fixture'), block(page, 's27-auto'), block(page, 's27-liga')
    lnb = block(page, 's27-lnb').get('partidos', {})
    manana = (hoy + timedelta(days=1)).strftime('%Y-%m-%d')
    # partidos ya jugados (fixture manual + liga), para no tomar uno jugado como próximo
    jugados = {(key(p['rival']), p['local']) for p in lnb.values()}
    pend = [g for g in fx if g.get('idsc') is None and (key(g['rival']), g['local']) not in jugados and g['fecha'] >= hoy.strftime('%Y-%m-%d')]
    g = next((x for x in pend if x['fecha'] == manana), None)
    if not g and prueba and pend:
        g = pend[0]
    if not g:
        return None
    rk = key(g['rival'])
    nxt = auto.get('next') or {}
    hora = g.get('hora')
    if nxt.get('rival') and key(nxt['rival']) == rk:
        mh = re.search(r'(\d{2}:\d{2})', nxt.get('fecha', ''))
        hora = mh.group(1) if mh else hora
    # tabla (ordenada por % de victorias, como la LNB)
    st = sorted(auto.get('standings') or [], key=lambda r: (-(r['pg'] / r['pj'] if r['pj'] else 0), -(r['pf'] - r['pc'])))
    pos = {key(r['team']): (i + 1, r) for i, r in enumerate(st)}
    me, rv = pos.get('independiente'), pos.get(rk)
    # proyección congelada por el robot
    proj = None
    for p in (auto.get('proyecciones') or {}).values():
        if key(p.get('rival')) == rk and str(p.get('date', ''))[:10] in (g['fecha'], manana):
            proj = p
    # forma y cuartos del rival (365scores)
    R = auto.get('rival') if auto.get('rival') and key(auto['rival'].get('name')) == rk else None
    forma = (R or {}).get('games', [])[-5:]
    qs = [x for x in (R or {}).get('games', []) if x.get('cuartos') and len(x['cuartos']) >= 4]
    qd = [sum(x['cuartos'][q][0] - x['cuartos'][q][1] for x in qs) / len(qs) for q in range(4)] if len(qs) >= 3 else None
    # figuras del rival (planillas de la liga)
    figuras = []
    eqid = next((i for i, e in (liga.get('equipos') or {}).items() if key(e['nombre']) == rk), None)
    if eqid:
        cols = liga['cols']
        ix = {c: i for i, c in enumerate(cols)}
        for r in liga['jugadores']:
            if str(r[ix['eq']]) != str(eqid) or r[ix['min']] < 50:
                continue
            P = {c: r[ix[c]] for c in cols}
            P['ip'] = (P['pts'] + P['ast'] * 1.3 + P['ro'] * 1.3 + P['rd'] * 1.1 + P['rec'] * 1.4 + P['tap'] * 1.3
                       - P['perd'] * 1.3 + P['frec'] * 0.7 - P['fcom'] * 0.6) / P['min'] * 10
            figuras.append(P)
        figuras.sort(key=lambda p: -p['ip'])
    return {'g': g, 'hora': hora, 'me': me, 'rv': rv, 'proj': proj, 'forma': forma, 'qd': qd, 'figuras': figuras[:3]}


def html_mail(d):
    g = d['g']
    e = html.escape
    cond = 'Local · El Gigante de la Ruta 9' if g['local'] else f'Visitante · {g["sede"]}'
    filas = []
    if d['rv']:
        p, r = d['rv']
        filas.append(f'<b>{e(g["rival"])}</b>: {p}° con {r["pg"]}-{r["pp"]} · {fmt(r["pf"] / r["pj"])} a favor y {fmt(r["pc"] / r["pj"])} en contra por partido.')
    if d['me']:
        p, r = d['me']
        filas.append(f'<b>IDSC</b>: {p}° con {r["pg"]}-{r["pp"]} · {fmt(r["pf"] / r["pj"])} a favor y {fmt(r["pc"] / r["pj"])} en contra por partido.')
    if d['forma']:
        filas.append('Forma del rival (últimos 5): ' + ' '.join(('G' if x['pts'] > x['opp'] else 'P') for x in d['forma']) + '.')
    if d['qd']:
        w = min(range(4), key=lambda q: d['qd'][q]); b = max(range(4), key=lambda q: d['qd'][q])
        filas.append(f'Cuartos: el rival pierde el {w + 1}° cuarto ({fmt(d["qd"][w])} de promedio) y gana el {b + 1}° ({"+" if d["qd"][b] > 0 else ""}{fmt(d["qd"][b])}).')
    proj = ''
    if d['proj']:
        p = d['proj']
        proj = (f'<div style="margin:18px 0;padding:14px 18px;border:1px solid #F5A623;border-radius:10px;background:#FFF8EC;">'
                f'<div style="font-size:12px;color:#8a6d3b;letter-spacing:1px;">PROYECCIÓN DEL MODELO</div>'
                f'<div style="font-size:26px;font-weight:bold;color:#0A1628;">IDSC {round(p["pts_idsc"])} – {round(p["pts_rival"])}</div>'
                f'<div style="font-size:14px;color:#333;">{round(p["p"] * 100)}% de probabilidad de victoria</div></div>')
    fig = ''
    if d['figuras']:
        fig = ('<div style="font-size:12px;color:#666;letter-spacing:1px;margin-top:18px;">SUS FIGURAS (IP10)</div><table style="border-collapse:collapse;font-size:14px;margin-top:6px;">' +
               ''.join(f'<tr><td style="padding:4px 12px 4px 0;"><b>{e(p["n"])}</b></td><td style="padding:4px 12px 4px 0;">IP10 {fmt(p["ip"])}</td>'
                       f'<td style="padding:4px 0;color:#555;">{fmt(p["pts"] / p["pj"])} pts · {fmt((p["ro"] + p["rd"]) / p["pj"])} reb · {fmt(p["ast"] / p["pj"])} ast</td></tr>' for p in d['figuras']) +
               '</table>')
    return f"""<div style="font-family:Arial,Helvetica,sans-serif;max-width:600px;color:#0A1628;">
  <div style="background:#0A1628;color:#fff;padding:18px 22px;border-radius:12px 12px 0 0;">
    <div style="font-size:12px;letter-spacing:2px;color:#F5A623;">IDSC OLIVA · INFORME PRE-PARTIDO</div>
    <div style="font-size:24px;font-weight:bold;margin-top:6px;">Mañana: IDSC vs {e(g['rival'])}</div>
    <div style="font-size:14px;color:#c9d3df;margin-top:4px;">{dia_txt(g['fecha']).capitalize()}{' · ' + d['hora'] + ' hs' if d['hora'] else ''} · {e(cond)}</div>
  </div>
  <div style="border:1px solid #e3e7ee;border-top:none;padding:18px 22px;border-radius:0 0 12px 12px;">
    {proj}
    <ul style="padding-left:18px;font-size:14px;line-height:1.6;margin:0;">{''.join('<li>' + f + '</li>' for f in filas)}</ul>
    {fig}
    <div style="margin-top:22px;"><a href="{DASHBOARD}#rival2627" style="background:#F5A623;color:#0A1628;text-decoration:none;font-weight:bold;padding:11px 18px;border-radius:8px;display:inline-block;">Ver el informe completo del rival →</a></div>
    <div style="font-size:12px;color:#888;margin-top:16px;">Clave del dashboard: la de siempre. Mail automático del robot de IDSC (GitHub), con datos de 365scores y de las planillas oficiales de la liga.</div>
  </div>
</div>"""


def main():
    prueba = os.environ.get('PRUEBA', '').lower() in ('1', 'true', 'si', 'sí')
    hoy = datetime.strptime(os.environ['HOY'], '%Y-%m-%d') if os.environ.get('HOY') else datetime.now(AR)
    page = open('index.html', encoding='utf-8').read()
    d = armar(page, hoy, prueba)
    if not d:
        print(f'Mañana ({(hoy + timedelta(days=1)).strftime("%d/%m")}) no juega IDSC: no se manda nada.')
        return
    asunto = f'🏀 Mañana IDSC vs {d["g"]["rival"]} · {dia_txt(d["g"]["fecha"])}{" " + d["hora"] + " hs" if d["hora"] else ""} · Informe pre-partido'
    if prueba:
        asunto = '[PRUEBA] ' + asunto
    cuerpo = html_mail(d)
    if '--ver' in sys.argv:
        open('recordatorio_preview.html', 'w', encoding='utf-8').write(cuerpo)
        print('Asunto:', asunto, '\nGuardado en recordatorio_preview.html (no se envió)')
        return
    user, pwd = os.environ.get('GMAIL_USER', '').strip(), os.environ.get('GMAIL_APP_PASSWORD', '').replace(' ', '').strip()
    to = [x.strip() for x in os.environ.get('MAIL_TO', '').split(',') if x.strip()]
    if not user or not pwd:
        # todavía no se configuró el mail: no es un error, simplemente no se envía
        print('⚠️  Faltan los secretos GMAIL_USER y/o GMAIL_APP_PASSWORD en GitHub: el recordatorio no se envía.')
        print('    Asunto que se hubiera enviado:', asunto)
        return
    if prueba or not to:
        to = [user]
    msg = MIMEMultipart('alternative')
    msg['Subject'], msg['From'], msg['To'] = asunto, f'IDSC Oliva · Análisis <{user}>', ', '.join(to)
    if not prueba and user not in to:
        msg['Cc'] = user
    msg.attach(MIMEText(cuerpo, 'html', 'utf-8'))
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30) as s:
        s.login(user, pwd)
        s.sendmail(user, to + ([user] if msg['Cc'] else []), msg.as_string())
    print(f'✅ Enviado a {", ".join(to)}' + (f' (copia a {user})' if msg['Cc'] else '') + f': {asunto}')


if __name__ == '__main__':
    main()
