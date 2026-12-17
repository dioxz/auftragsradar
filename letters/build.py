"""Build print-ready cover letters (DIN 5008, A4, window envelope DL) as PDF.

Usage: python3 letters/build.py            -> letters/out/<firm>.pdf
Sender details come from letters/sender.json, recipients from letters/recipients.json.
Letters go by post only. No e-mail to anyone who has not asked for it (§ 7 UWG).
"""
import datetime as dt, html, json, os, re, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'out')
e = html.escape

CSS = """
@page{size:A4;margin:0}
*{box-sizing:border-box;margin:0;padding:0}
body{font:11pt/1.45 "Helvetica Neue",Helvetica,Arial,sans-serif;color:#000}
.page{position:relative;width:210mm;height:297mm}
.head{position:absolute;top:14mm;left:25mm;right:20mm;display:flex;justify-content:space-between;align-items:baseline;border-bottom:1.5pt solid #000;padding-bottom:3mm}
.brand{font-weight:700;letter-spacing:.14em;text-transform:uppercase;font-size:10.5pt}
.head .contact{font:9pt/1.35 Georgia,"Times New Roman",serif;text-align:right}
.back{position:absolute;top:44mm;left:25mm;white-space:nowrap;font:7pt Georgia,"Times New Roman",serif;border-bottom:.5pt solid #000;padding-bottom:1mm}
.addr{position:absolute;top:51mm;left:25mm;width:85mm;height:40mm;font-size:11pt}
.date{position:absolute;top:98mm;right:20mm;font:10pt Georgia,"Times New Roman",serif}
.body{position:absolute;top:105mm;left:25mm;right:20mm}
.subj{font-weight:700;margin-bottom:8mm}
.body p{margin-bottom:4mm}
.sig{margin-top:8mm}
.foot{position:absolute;bottom:12mm;left:25mm;right:20mm;border-top:.5pt solid #000;padding-top:2mm;font:7.5pt/1.4 Georgia,"Times New Roman",serif}
.fold{position:absolute;left:5mm;width:4mm;border-top:.5pt solid #000}
"""


def build(sender, r, today):
    name, street, city = sender['name'], sender['street'], sender['city']
    back = f"{e(name)} · {e(street)} · {e(city)}"
    addr = '<br>'.join(e(x) for x in r['address'])
    paras = ''.join(f'<p>{e(p)}</p>' for p in r['paragraphs'])
    return f"""<!doctype html><html lang=de><meta charset=utf-8><style>{CSS}</style>
<div class=page>
<div class=fold style="top:105mm"></div><div class=fold style="top:148.5mm"></div><div class=fold style="top:210mm"></div>
<div class=head><span class=brand>{e(sender['brand'])}</span><span class=contact>{e(name)}<br>{e(street)}, {e(city)}<br>{e(sender['email'])}</span></div>
<div class=back>{back}</div>
<div class=addr>{addr}</div>
<div class=date>Forchheim, {today:%d.%m.%Y}</div>
<div class=body>
<div class=subj>{e(r['subject'])}</div>
<p>{e(r['salutation'])}</p>
{paras}
<p class=sig>Mit freundlichen Grüßen</p>
<p style="margin-top:12mm">{e(name)}<br>{e(sender['brand'])}</p>
<p style="margin-top:6mm;font:9.5pt Georgia,serif">Anlage: Liste der offenen Elektro-Ausschreibungen in Ober- und Mittelfranken</p>
</div>
<div class=foot>{e(sender['brand'])} ist ein privater Dienst und keine Behörde. Ihre Geschäftsanschrift haben wir aus Ihrem öffentlichen Impressum.
Wir nutzen sie nur für dieses Schreiben und geben sie nicht weiter. Verantwortlich: {e(name)}, {e(street)}, {e(city)}, {e(sender['email'])}.
Wenn Sie keine Post mehr von uns möchten, genügt eine kurze Nachricht. Dann löschen wir Ihre Anschrift.</div>
</div></html>"""


def main():
    sender = json.load(open(os.path.join(HERE, 'sender.json'), encoding='utf-8'))
    missing = [k for k, v in sender.items() if not v or v.startswith('[')]
    if missing:
        print('Fill in letters/sender.json first:', ', '.join(missing), '(draft PDFs still written, marked ENTWURF)', file=sys.stderr)
    chrome = next((shutil.which(b) for b in ('google-chrome', 'chromium', 'chromium-browser') if shutil.which(b)), None)
    os.makedirs(OUT, exist_ok=True)
    today = dt.date.today()
    for r in json.load(open(os.path.join(HERE, 'recipients.json'), encoding='utf-8')):
        page = build(sender, r, today)
        if missing:
            page = page.replace('<div class=page>', '<div class=page><div style="position:absolute;top:4mm;left:25mm;font:700 9pt Helvetica">ENTWURF · Absender noch eintragen</div>')
        slug = re.sub(r'\W+', '-', r['address'][0]).strip('-')
        tmp = os.path.join(OUT, slug + '.html')
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(page)
        subprocess.run([chrome, '--headless', '--no-sandbox', '--disable-gpu', '--no-pdf-header-footer',
                        f'--print-to-pdf={os.path.join(OUT, slug + ".pdf")}', 'file://' + tmp], check=True, capture_output=True)
        os.remove(tmp)
        print('written', slug + '.pdf')


if __name__ == '__main__':
    main()
