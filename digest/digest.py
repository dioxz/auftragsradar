#!/usr/bin/env python3
"""Weekly tender digest.

Pulls the daily notice exports of the German public procurement notice service
(oeffentlichevergabe.de, open data, covers EU-wide and national tenders), keeps the
open tenders for one trade in one region, and writes a plain-German digest page.

    python3 digest/digest.py --trade elektro --region franken --days 7

Output: docs/digest/<trade>-<region>/<date>.html, latest.html and latest.json.
No dependencies beyond the Python standard library.
"""
import argparse, datetime as dt, html, io, json, os, re, shutil, subprocess, sys, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

EXPORT = 'https://oeffentlichevergabe.de/api/notice-exports?pubDay={day}&format=eforms.zip'

# Trades: CPV prefixes that belong to the trade. Edit here to add a trade.
TRADES = {
    'elektro': {
        'name': 'Elektro',
        'cpv': ('4531', '45315', '45316', '45317', '45314', '09331', '09332', '3121', '3122', '31681', '51110', '50711'),
        'exclude': ('453131',),  # lifts are their own trade
    },
    'haustechnik': {
        'name': 'Heizung, Lüftung, Sanitär',
        'cpv': ('4533', '42511', '39715', '50720', '50721'),
        'exclude': (),
    },
    'dach': {'name': 'Dach und Klempner', 'cpv': ('45261',), 'exclude': ()},
    'maler': {'name': 'Maler und Lackierer', 'cpv': ('45442', '45440'), 'exclude': ()},
    'schreiner': {'name': 'Fenster, Türen, Schreiner', 'cpv': ('45421',), 'exclude': ()},
    'reinigung': {'name': 'Gebäudereinigung', 'cpv': ('9091',), 'exclude': ()},
}

# Regions: NUTS-3 prefixes.
REGIONS = {
    'franken': {'name': 'Ober- und Mittelfranken', 'nuts': ('DE24', 'DE25')},
    'oberfranken': {'name': 'Oberfranken', 'nuts': ('DE24',)},
    'mittelfranken': {'name': 'Mittelfranken', 'nuts': ('DE25',)},
}

NUTS_NAMES = {
    'DE241': 'Bamberg', 'DE242': 'Bayreuth', 'DE243': 'Coburg', 'DE244': 'Hof', 'DE245': 'Lkr. Bamberg',
    'DE246': 'Lkr. Bayreuth', 'DE247': 'Lkr. Coburg', 'DE248': 'Lkr. Forchheim', 'DE249': 'Lkr. Hof',
    'DE24A': 'Lkr. Kronach', 'DE24B': 'Lkr. Kulmbach', 'DE24C': 'Lkr. Lichtenfels', 'DE24D': 'Lkr. Wunsiedel',
    'DE251': 'Ansbach', 'DE252': 'Erlangen', 'DE253': 'Fürth', 'DE254': 'Nürnberg', 'DE255': 'Schwabach',
    'DE256': 'Lkr. Ansbach', 'DE257': 'Lkr. Erlangen-Höchstadt', 'DE258': 'Lkr. Fürth',
    'DE259': 'Lkr. Nürnberger Land', 'DE25A': 'Lkr. Neustadt/Aisch-Bad Windsheim', 'DE25B': 'Lkr. Roth',
    'DE25C': 'Lkr. Weißenburg-Gunzenhausen',
}


# ---------------------------------------------------------------- XML helpers (namespace-agnostic)
def ln(el):
    return el.tag.rsplit('}', 1)[-1]


def kids(el, name):
    return [c for c in el if ln(c) == name]


def path(el, *names):
    """All elements reached by following child names in order."""
    cur = [el]
    for n in names:
        cur = [c for e in cur for c in e if ln(c) == n]
    return cur


def text(el, *names):
    for e in path(el, *names):
        if e.text and e.text.strip():
            return e.text.strip()
    return ''


def descendants(el, name):
    return [e for e in el.iter() if ln(e) == name]


# ---------------------------------------------------------------- parsing
def lot_title(lot_name, project, description):
    # some buyers give every lot the project's name; then the trade is in the description
    name = lot_name or project
    if project and lot_name and lot_name.strip() == project.strip() and description:
        first = description.strip().splitlines()[0].strip()
        if len(first) > 70:
            first = first[:70].rsplit(' ', 1)[0] + ' …'
        if first and first.lower() not in name.lower():
            name = f'{name}: {first}'
    return name


def parse_notice(xml_bytes):
    root = ET.fromstring(xml_bytes)
    if ln(root) != 'ContractNotice':
        return []
    notice_id = next((e.text for e in kids(root, 'ID') if e.get('schemeName') == 'notice-id'), '')
    version = text(root, 'VersionID')
    issued = text(root, 'IssueDate')[:10]
    # organisations: id -> name
    orgs = {}
    for comp in descendants(root, 'Company'):
        oid = text(comp, 'PartyIdentification', 'ID')
        name = text(comp, 'PartyName', 'Name')
        if oid:
            orgs[oid] = name
    buyer_id = text(root, 'ContractingParty', 'Party', 'PartyIdentification', 'ID')
    buyer = orgs.get(buyer_id, '')
    proj_title = text(root, 'ProcurementProject', 'Name')
    out = []
    for lot in kids(root, 'ProcurementProjectLot'):
        pp = (kids(lot, 'ProcurementProject') or [None])[0]
        if pp is None:
            continue
        main_cpv = text(pp, 'MainCommodityClassification', 'ItemClassificationCode')
        cpv = [e.text.strip() for e in descendants(pp, 'ItemClassificationCode') if e.text]
        nuts = [e.text.strip() for e in descendants(pp, 'CountrySubentityCode') if e.text]
        city = text(pp, 'RealizedLocation', 'Address', 'CityName')
        deadline = text(lot, 'TenderingProcess', 'TenderSubmissionDeadlinePeriod', 'EndDate')[:10]
        start = text(pp, 'PlannedPeriod', 'StartDate')[:10]
        end = text(pp, 'PlannedPeriod', 'EndDate')[:10]
        dur = path(pp, 'PlannedPeriod', 'DurationMeasure')
        duration = ''
        if dur and dur[0].text:
            unit = {'DAY': 'Tage', 'MONTH': 'Monate', 'YEAR': 'Jahre', 'WEEK': 'Wochen'}.get(dur[0].get('unitCode', ''), '')
            duration = f"{dur[0].text.strip()} {unit}".strip()
        value = text(pp, 'RequestedTenderTotal', 'EstimatedOverallContractAmount')
        docs = text(lot, 'TenderingTerms', 'CallForTendersDocumentReference', 'Attachment', 'ExternalReference', 'URI')
        sme = text(pp, 'SMESuitableIndicator') == 'true'
        out.append({
            'notice': notice_id, 'version': version, 'issued': issued, 'buyer': buyer,
            'project': proj_title, 'title': lot_title(text(pp, 'Name'), proj_title, text(pp, 'Description')),
            'description': text(pp, 'Description'), 'main_cpv': main_cpv, 'cpv': cpv, 'nuts': nuts, 'city': city,
            'deadline': deadline, 'start': start, 'end': end, 'duration': duration,
            'value': float(value) if re.fullmatch(r'[\d.]+', value or '') else None,
            'docs': docs, 'sme': sme,
        })
    return out


def fetch_day(day, cache_dir):
    fn = os.path.join(cache_dir, f'{day}.zip')
    if not os.path.exists(fn):
        req = urllib.request.Request(EXPORT.format(day=day), headers={'User-Agent': 'tender-digest'})
        with urllib.request.urlopen(req, timeout=180) as r:
            data = r.read()
        with open(fn, 'wb') as f:
            f.write(data)
    with open(fn, 'rb') as f:
        data = f.read()
    lots = []
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return lots  # no notices that day (weekend) or not published yet
    for name in z.namelist():
        if not name.endswith('.xml'):
            continue
        try:
            lots += parse_notice(z.read(name))
        except ET.ParseError:
            continue
    return lots


# ---------------------------------------------------------------- selection
def matches(lot, trade, region):
    if not any(n.startswith(region['nuts']) for n in lot['nuts']):
        return False
    def hit(c):
        return c.startswith(trade['cpv']) and not (trade['exclude'] and c.startswith(trade['exclude']))
    main = lot.get('main_cpv') or (lot['cpv'][0] if lot['cpv'] else '')
    if hit(main):
        return True
    # a generic main code ("building works", "hospital") with the trade in the extra codes still counts
    generic = main.startswith(('45000', '452100', '45210', '45211', '45212', '45213', '45214', '45215', '45216', '45453', '45454'))
    return generic and any(hit(c) for c in lot['cpv'])


def size_label(lot):
    v = lot['value']
    if v:
        if v < 100_000:
            return 'klein'
        if v < 500_000:
            return 'mittel'
        if v < 2_000_000:
            return 'groß'
        return 'sehr groß'
    return ''


# ---------------------------------------------------------------- output
def de_date(iso):
    try:
        return dt.date.fromisoformat(iso[:10]).strftime('%d.%m.%Y')
    except ValueError:
        return ''


def month(iso):
    try:
        return dt.date.fromisoformat(iso[:10]).strftime('%m/%Y')
    except ValueError:
        return ''


def place(lot):
    names = [NUTS_NAMES[n] for n in lot['nuts'] if n in NUTS_NAMES]
    return lot['city'] or (names[0] if names else '')


def period(lot):
    if lot['start'] and lot['end']:
        a, b = month(lot['start']), month(lot['end'])
        return a if a == b else f'{a} – {b}'
    if lot['start']:
        return f"ab {month(lot['start'])}"
    return lot['duration']


def short(s, n=260):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n].rsplit(' ', 1)[0] + ' …'


def euro(v):
    return f"{v:,.0f}\u00a0€".replace(',', '.') if v else ''


BRAND = 'Auftragsdienst Franken'


def render(lots, trade, region, today, printable=False):
    e = html.escape
    sme = [l for l in lots if l['sme']]
    tday = today.isoformat()
    week = today.isocalendar()[1]

    def days_left(l):
        try:
            return (dt.date.fromisoformat(l['deadline'][:10]) - today).days
        except ValueError:
            return 999

    def due(l):
        d = days_left(l)
        cls = 'u1' if d < 14 else 'u2' if d < 28 else 'u3'
        return f'<span class="due {cls}">{de_date(l["deadline"])}</span><small>{d} Tage</small>'

    def size(l):
        v = euro(l['value'])
        return f'{size_label(l)}<small>ca. {v}</small>' if v else '<small>k. A.</small>'

    def link(l):
        if not l['docs']:
            return ''
        if printable:  # no links in the PDF: name the platform instead, documents on request
            host = re.sub(r'^www\.', '', urllib.parse.urlsplit(l['docs']).netloc)
            return f'<small>{e(host)}</small>'
        return '<a href="%s">Unterlagen</a>' % e(l['docs'])

    rows = ''.join(
        f"<tr><td><b>{e(short(l['title'], 140))}</b><small>{e(l['buyer'])}</small></td>"
        f"<td>{e(place(l))}</td><td class=nw>{due(l)}</td><td class=nw>{e(period(l))}</td><td class=nw>{size(l)}</td>"
        f"<td>{'<span class=tag>KMU</span>' if l['sme'] else ''}</td><td class=nw>{link(l)}</td></tr>"
        for l in lots)
    picks = ''.join(
        f"<div class=pick><div class=pick-h><b>{e(short(l['title'], 120))}</b>{due(l)}</div>"
        f"<small>{e(place(l))} &middot; {e(l['buyer'])}</small><p>{e(short(l['description']))}</p>{link(l)}</div>"
        for l in sme[:6])
    first = min((l['deadline'] for l in lots), default='')
    urgent = sum(1 for l in lots if days_left(l) < 14)
    return f"""<!doctype html><html lang=de><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>{e(BRAND)} &middot; {e(trade['name'])} &middot; KW {week}</title>
<style>
*{{box-sizing:border-box;border-radius:0}}
body{{margin:0;background:#fff;color:#0b0f14;font:15px/1.5 "Helvetica Neue",Helvetica,Arial,sans-serif}}
.w{{max-width:1120px;margin:0 auto;padding:0 24px}}
.bar{{background:#0b0f14;color:#fff}}
.bar .w{{display:flex;justify-content:space-between;align-items:baseline;padding-top:14px;padding-bottom:14px}}
.logo{{font-weight:700;letter-spacing:.14em;text-transform:uppercase;font-size:13px}}
.meta{{font:italic 13px/1.4 Georgia,'Times New Roman',serif;color:#aab4c0}}
h1{{font-size:30px;line-height:1.15;margin:28px 0 24px;font-weight:700;letter-spacing:-.01em}}
.lead{{margin:0 0 24px;color:#3b4652}}
.kpi{{display:grid;grid-template-columns:repeat(4,1fr);border:2px solid #0b0f14}}
.kpi div{{padding:16px 18px;border-right:1px solid #0b0f14}} .kpi div:last-child{{border-right:0}}
.kpi b{{display:block;font-size:40px;line-height:1;font-weight:700;font-variant-numeric:tabular-nums}}
.kpi span{{display:block;margin-top:8px;font-size:12px;letter-spacing:.06em;text-transform:uppercase;font-weight:600}}
.kpi .hot{{background:#c8102e;color:#fff}}
h2{{font-size:13px;letter-spacing:.12em;text-transform:uppercase;margin:40px 0 0;padding-bottom:8px;border-bottom:2px solid #0b0f14}}
table{{width:100%;border-collapse:collapse;font-size:14px}}
th{{text-align:left;font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:#3b4652;padding:10px 10px;border-bottom:1px solid #0b0f14}}
td{{padding:12px 10px;border-bottom:1px solid #d5dbe1;vertical-align:top}}
td small,.pick small{{display:block;color:#5a6672;font:13px/1.4 Georgia,'Times New Roman',serif;margin-top:3px}}
.nw{{white-space:nowrap}}
.due{{display:inline-block;font-weight:700;padding:1px 6px;font-variant-numeric:tabular-nums}}
.u1{{background:#c8102e;color:#fff}} .u2{{background:#f2c200;color:#0b0f14}} .u3{{border:1px solid #0b0f14}}
.tag{{display:inline-block;border:1px solid #0b6b3a;color:#0b6b3a;font-size:11px;font-weight:700;letter-spacing:.06em;padding:1px 5px}}
a{{color:#0b0f14;font-weight:700;text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:3px}}
.key{{font:13px/1.5 Georgia,'Times New Roman',serif;color:#3b4652;margin:10px 0 0}} .key .due{{margin:0 4px}}
.picks{{display:grid;grid-template-columns:1fr 1fr;border-top:1px solid #0b0f14}}
.pick{{padding:16px 18px 18px 0;border-bottom:1px solid #d5dbe1}} .pick:nth-child(odd){{padding-right:24px;border-right:1px solid #d5dbe1}} .pick:nth-child(even){{padding-left:24px}}
.pick-h{{display:flex;justify-content:space-between;gap:12px}} .pick-h small{{display:none}} .pick p{{margin:8px 0 10px;font-size:14px}}
.foot{{margin:44px 0 40px;padding-top:12px;border-top:2px solid #0b0f14;font:13px/1.5 Georgia,'Times New Roman',serif;color:#3b4652}}
@media (max-width:760px){{.kpi,.picks{{grid-template-columns:1fr 1fr}} .pick{{border-right:0!important;padding:14px 0!important}}}}
@page{{size:A4 landscape;margin:10mm 12mm}}
@media print{{*{{-webkit-print-color-adjust:exact;print-color-adjust:exact}} body{{font-size:12px}} .w{{max-width:none;padding:0}} .bar .w{{padding:10px 14px}}
 h1{{font-size:22px;margin:16px 0 14px}} .kpi b{{font-size:30px}} .kpi div{{padding:10px 12px}} table{{font-size:11.5px}} td{{padding:7px 6px}} th{{padding:6px}}
 .kpi{{grid-template-columns:repeat(4,1fr)!important}} .picks{{grid-template-columns:1fr 1fr!important}} td small,.pick small{{font-size:10.5px}} tr,.pick{{break-inside:avoid}} h2{{margin-top:22px}} .pick p{{font-size:11.5px}}}}
</style>
<div class=bar><div class=w><span class=logo>{e(BRAND)}</span><span class=meta>Lagebericht KW {week}, {de_date(tday)}</span></div></div>
<div class=w>
<h1>{e(trade['name'])}: Ihre öffentlichen Aufträge in {e(region['name'])}</h1>
<div class=kpi>
<div><b>{len(lots)}</b><span>{'Auftrag wartet' if len(lots) == 1 else 'Aufträge warten'} auf Ihr Angebot</span></div>
<div><b>{len(sme)}</b><span>{'passt' if len(sme) == 1 else 'passen'} zu Betrieben Ihrer Größe</span></div>
<div class="{'hot' if urgent else ''}"><b>{urgent}</b><span>{'Frist läuft' if urgent == 1 else 'Fristen laufen'} in unter 2 Wochen ab</span></div>
<div><b>{de_date(first)[:6] if first else '–'}</b><span>Ihre nächste Abgabefrist</span></div>
</div>
<h2>Offene Ausschreibungen &middot; nach Frist</h2>
<table><tr><th>Auftrag &middot; Auftraggeber</th><th>Ort</th><th>Abgabe bis</th><th>Ausführung</th><th>Größe</th><th>Für KMU</th><th>{'Unterlagen bei' if printable else ''}</th></tr>{rows}</table>
<p class=key>Frist: <span class="due u1">unter 2 Wochen</span><span class="due u2">unter 4 Wochen</span><span class="due u3">mehr Zeit</span> &middot; KMU: Der Auftraggeber wünscht sich ausdrücklich kleine und mittlere Betriebe.</p>
{('<h2>Für kleinere Betriebe</h2><div class=picks>' + picks + '</div>') if picks else ''}
<div class=foot><b>{e(BRAND)}</b> &middot; Quelle: Bekanntmachungsservice des Bundes (oeffentlichevergabe.de). Alle Angaben ohne Gewähr, maßgeblich sind die Unterlagen des Auftraggebers. Wir sind ein privater Dienst und keine Behörde.{'' if printable else ' &middot; <a href="../../impressum.html">Impressum</a> &middot; <a href="../../datenschutz.html">Datenschutz</a>'}</div>
</div>
</html>"""


def write_pdf(page, out):
    chrome = next((shutil.which(b) for b in ('google-chrome', 'chromium', 'chromium-browser') if shutil.which(b)), None)
    if not chrome:
        print('no Chrome found, PDF skipped', file=sys.stderr)
        return
    tmp = os.path.abspath(out + '.tmp.html')
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(page)
    subprocess.run([chrome, '--headless', '--no-sandbox', '--disable-gpu', '--no-pdf-header-footer',
                    f'--print-to-pdf={os.path.abspath(out)}', 'file://' + tmp], check=True, capture_output=True)
    os.remove(tmp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--trade', default='elektro', choices=TRADES)
    ap.add_argument('--region', default='franken', choices=REGIONS)
    ap.add_argument('--days', type=int, default=60, help='how many days of notices to read (open tenders can be weeks old)')
    ap.add_argument('--min-days-left', type=int, default=3)
    ap.add_argument('--out', default='docs/digest')
    ap.add_argument('--cache', default='.digest-cache')
    ap.add_argument('--pdf', action='store_true', help='also write a print version without links as PDF (needs Chrome)')
    a = ap.parse_args()
    trade, region = TRADES[a.trade], REGIONS[a.region]
    today = dt.date.today()
    os.makedirs(a.cache, exist_ok=True)
    lots = []
    for i in range(1, a.days + 1):
        day = (today - dt.timedelta(days=i)).isoformat()
        try:
            lots += fetch_day(day, a.cache)
        except Exception as ex:  # one missing day should not stop the digest
            print(f'{day}: {ex}', file=sys.stderr)
    cutoff = (today + dt.timedelta(days=a.min_days_left)).isoformat()
    sel = [l for l in lots if matches(l, trade, region) and l['deadline'] and l['deadline'] >= cutoff]
    # a notice can be republished (corrections): keep the newest version per buyer and title
    best = {}
    for l in sel:
        k = (l['buyer'].lower(), re.sub(r'\W+', '', l['title'].lower()))
        if k not in best or (l['issued'], l['version']) > (best[k]['issued'], best[k]['version']):
            best[k] = l
    sel = sorted(best.values(), key=lambda l: (l['deadline'], l['title']))
    folder = os.path.join(a.out, f'{a.trade}-{a.region}')
    os.makedirs(folder, exist_ok=True)
    page = render(sel, trade, region, today)
    for fn in (f'{today.isoformat()}.html', 'latest.html'):
        with open(os.path.join(folder, fn), 'w', encoding='utf-8') as f:
            f.write(page)
    if a.pdf:
        write_pdf(render(sel, trade, region, today, printable=True), os.path.join(folder, f'{a.trade}-{a.region}-{today.isoformat()}.pdf'))
    with open(os.path.join(folder, 'latest.json'), 'w', encoding='utf-8') as f:
        json.dump({'date': today.isoformat(), 'trade': a.trade, 'region': a.region, 'tenders': sel}, f, ensure_ascii=False, indent=1)
    print(f'{trade["name"]} / {region["name"]}: {len(sel)} open tenders from {len(lots)} lots read')


if __name__ == '__main__':
    main()
