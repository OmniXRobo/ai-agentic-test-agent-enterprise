"""23.16.0: an offline test site of hard-to-automate components, for the Universal Element Identification Engine.

Every page load gives elements new random ids and class names (as CSS-in-JS frameworks do). ``?v=b`` is the same
application after a redesign: sections in another order, extra wrapper divs, table rows shuffled with a new row on top,
dropdown and suggestion options in another order, the identical "Delete" cards swapped, a slower AJAX response.
Nothing in the page carries a test id. Every action the application sees is reported to the server (``/ev?n=...``),
so a test checks what the application received, independently of the automation engine.

Components: a button with no id in nested divs, a clickable SVG icon (a div with a click handler, no button),
a custom dropdown, an autocomplete, a date picker, a table with three identical "Select" buttons (business key = city),
two identical "Delete" buttons in different cards, nested iframes, an open shadow-DOM widget, a delayed (AJAX) button,
a virtualized list, a text field and a password field.
"""

from __future__ import annotations

import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MAIN = r"""<!doctype html><html><head><meta charset="utf-8"><title>Hard components</title><style>
body{font-family:sans-serif;margin:12px} section{border:1px solid #ccc;margin:6px 0;padding:6px}
.pop{border:1px solid #888;background:#fff;padding:4px;list-style:none;margin:0}
.pop li{padding:3px;cursor:pointer} .cal{display:grid;grid-template-columns:repeat(7,32px);gap:2px}
.cal div{cursor:pointer;text-align:center;border:1px solid #ddd} .icon{cursor:pointer;display:inline-block;padding:4px}
.vlist{height:150px;overflow:auto;position:relative;border:1px solid #999} .vrow{position:absolute;left:0;right:0;height:30px;cursor:pointer}
.narrow{max-width:520px}
</style></head><body><h1>Booking console</h1><div id="app"></div>
<script>
const B = new URLSearchParams(location.search).get('v') === 'b';
const rid = p => p + '-' + Math.random().toString(36).slice(2, 8) + Math.floor(Math.random() * 10);  // hash-like, as frameworks write them
// the time the page saw the action: two requests sent together can reach the server in either order
const ev = n => fetch('/ev?n=' + encodeURIComponent(n) + '&t=' + (performance.timeOrigin + performance.now()));
function el(tag, props, ...kids) {
  const e = document.createElement(tag);
  e.id = rid('x'); e.className = rid('css');
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'on') for (const [t, f] of Object.entries(v)) e.addEventListener(t, f);
    else if (k === 'cls') e.className += ' ' + v;
    else if (k === 'style') e.style.cssText = v;
    else e.setAttribute(k, v);
  }
  for (const c of kids) e.append(c);
  return e;
}
const wrap = n => B ? el('div', {}, el('div', {}, n)) : n;   // the redesign adds wrapper divs
const sec = (title, ...kids) => el('section', {}, el('h3', {}, title), ...kids);

const save = sec('Profile',
  el('div', {}, el('div', {}, el('label', {}, 'Full name ', el('input', {type: 'text', on: {change: e => ev('name:' + e.target.value)}})))),
  el('div', {}, el('label', {}, 'Password ', el('input', {type: 'password', on: {change: () => ev('password:set')}}))),
  el('div', {}, el('div', {}, el('div', {}, el('span', {cls: 'btn', on: {click: () => ev('save')}, style: 'cursor:pointer;border:1px solid;padding:2px'}, 'Save changes')))));

const svg = '<svg width="18" height="18" viewBox="0 0 24 24"><path d="M12 4V1L8 5l4 4V6a6 6 0 1 1-6 6H4a8 8 0 1 0 8-8z"/></svg>';
const icon = el('div', {cls: 'icon', title: 'Refresh data', on: {click: () => ev('refresh')}}); icon.innerHTML = svg;
const tools = sec('Toolbar', wrap(icon));

const tiers = B ? ['Gold', 'Bronze', 'Silver'] : ['Bronze', 'Silver', 'Gold'];
const list = el('ul', {cls: 'pop', role: 'listbox', style: 'display:none'},
  ...tiers.map(t => el('li', {role: 'option', on: {click: () => { ev('tier:' + t); list.style.display = 'none'; trig.textContent = t; }}}, t)));
const trig = el('div', {role: 'combobox', 'aria-label': 'Membership tier', style: 'border:1px solid;width:160px;cursor:pointer',
  on: {click: () => { list.style.display = 'block'; }}}, 'Choose tier');
const dropdown = sec('Membership', wrap(trig), list);

const cities = ['Dubai', 'Durban', 'Dublin'];
const sug = el('ul', {cls: 'pop', role: 'listbox', style: 'display:none'});
const ac = el('input', {type: 'text', placeholder: 'City', autocomplete: 'off', on: {input: e => {
  const q = e.target.value.toLowerCase(); sug.innerHTML = '';
  const hits = cities.filter(c => q && c.toLowerCase().startsWith(q)); if (B) hits.reverse();
  for (const c of hits) sug.append(el('li', {role: 'option', on: {click: () => { ac.value = c; sug.style.display = 'none'; ev('city:' + c); }}}, c));
  sug.style.display = hits.length ? 'block' : 'none';
}}});
const auto = sec('Destination', wrap(ac), sug);

const cal = el('div', {cls: 'cal', style: 'display:none'});
const days = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const lead = B ? 0 : 1;   // the redesign starts the week on Monday: every day moves in the grid
for (let i = 0; i < lead; i++) cal.append(el('span', {}));
const CAL_YEAR = __CAL_YEAR__;   // December of next year, so the recorded date is always in the future
for (let d = 1; d <= 31; d++) {
  const wd = days[new Date(CAL_YEAR, 11, d).getDay()];
  cal.append(el('div', {'aria-label': `${wd}, December ${d}, ${CAL_YEAR}`, on: {click: () => {
    const iso = CAL_YEAR + '-12-' + String(d).padStart(2, '0'); ev('date:' + iso); dateField.value = iso; cal.style.display = 'none'; }}}, String(d)));
}
const dateField = el('input', {type: 'text', readonly: 'readonly', 'aria-label': 'Travel date', placeholder: 'YYYY-MM-DD'});
const datep = sec('Travel date', wrap(dateField), wrap(el('button', {type: 'button', on: {click: () => { cal.style.display = 'grid'; }}}, 'Pick a date')), cal);

let rows = ['Kochi', 'Dubai', 'Paris'];
if (B) rows = ['Rome', 'Paris', 'Kochi', 'Dubai'];
const table = el('table', {}, el('thead', {}, el('tr', {}, el('th', {}, 'City'), el('th', {}, 'Fare'), el('th', {}, ''))),
  el('tbody', {}, ...rows.map((c, i) => el('tr', {}, el('td', {}, c), el('td', {}, String(300 + i * 40)),
    el('td', {}, el('button', {type: 'button', on: {click: () => ev('select:' + c)}}, 'Select'))))));
const flights = sec('Flights', wrap(table));

const card = name => el('div', {style: 'border:1px dashed #999;padding:4px;margin:4px'}, el('h4', {}, name + ' address'),
  el('p', {}, name === 'Billing' ? '1 Main St' : '22 Dock Rd'),
  el('button', {type: 'button', on: {click: () => ev('delete:' + name.toLowerCase())}}, 'Delete'));
const cards = B ? [card('Shipping'), card('Billing')] : [card('Billing'), card('Shipping')];
const addresses = sec('Addresses', ...cards.map(wrap));

const frames = sec('Payment', el('iframe', {src: '/outer.html' + location.search, title: 'Payment', style: 'width:420px;height:140px'}));

class SgWidget extends HTMLElement {
  connectedCallback() {
    const r = this.attachShadow({mode: 'open'});
    r.innerHTML = `<div class="${rid('w')}"><input placeholder="Promo code"><button type="button">Apply</button></div>`;
    r.querySelector('button').addEventListener('click', () => ev('promo:' + r.querySelector('input').value));
  }
}
customElements.define('sg-widget', SgWidget);
const shadow = sec('Promotions', wrap(document.createElement('sg-widget')));

const slot = el('div', {});
const ajax = sec('Reports', el('button', {type: 'button', on: {click: () => {
  slot.innerHTML = 'Loading...';
  setTimeout(() => { slot.innerHTML = ''; slot.append(el('button', {type: 'button', on: {click: () => ev('download')}}, 'Download report')); }, B ? 1800 : 900);
}}}, 'Build report'), slot);

const vl = el('div', {cls: 'vlist'}); const inner = el('div', {style: 'height:30000px'}); vl.append(inner);
function draw() {
  inner.innerHTML = ''; const first = Math.floor(vl.scrollTop / 30);
  for (let i = first; i < first + 6; i++) inner.append(el('div', {cls: 'vrow', style: `top:${i * 30}px`, on: {click: () => ev('item:' + i)}}, 'Passenger ' + i));
}
vl.addEventListener('scroll', draw);
const virt = sec('Passengers', vl);

let order = [save, tools, dropdown, auto, datep, flights, addresses, frames, shadow, ajax, virt];
if (B) order = [virt, ajax, addresses, flights, shadow, frames, datep, auto, dropdown, tools, save];
const app = document.getElementById('app');
if (B) app.className = 'narrow';
order.forEach(s => app.append(s));
draw();
</script></body></html>"""

OUTER = r"""<!doctype html><html><body><p>Card payment</p>
<iframe src="/inner.html" title="Card form" style="width:380px;height:80px"></iframe></body></html>"""

INNER = r"""<!doctype html><html><body><script>
const rid = p => p + '-' + Math.random().toString(36).slice(2, 8) + Math.floor(Math.random() * 10);  // hash-like, as frameworks write them
const b = document.createElement('button'); b.id = rid('b'); b.className = rid('css'); b.textContent = 'Confirm payment';
b.addEventListener('click', () => fetch('/ev?n=pay&t=' + (performance.timeOrigin + performance.now())));
document.body.append(b);
</script></body></html>"""

# December of next year: the recorded travel date never falls into the past (the playback refuses past dates)
CAL_YEAR = date.today().year + 1
PAGES = {"/main.html": MAIN.replace("__CAL_YEAR__", str(CAL_YEAR)), "/outer.html": OUTER, "/inner.html": INNER}


class HardSite:
    """The site on 127.0.0.1 with the list of events the application received, in the order the page saw them."""

    def record(self, name: str, t: float) -> None:
        # a field's change (on blur) and the click that caused the blur are sent at the same moment; the server
        # threads can receive them in either order, so the page's own time decides the order
        with self._lock:
            if len(self._times) != len(self.events):  # the list was cleared by a test
                self._times = [0.0] * len(self.events)
            i = len(self.events)
            while i and self._times[i - 1] > t:
                i -= 1
            self.events.insert(i, name)
            self._times.insert(i, t)

    def __init__(self) -> None:
        self.events: list[str] = []
        self._times: list[float] = []
        self._lock = threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                u = urlparse(self.path)
                if u.path == "/ev":
                    q = parse_qs(u.query)
                    site.record(q.get("n", [""])[0], float(q.get("t", ["0"])[0] or 0))
                    body, ctype = b"ok", "text/plain"
                elif u.path in PAGES:
                    body, ctype = PAGES[u.path].encode("utf-8"), "text/html; charset=utf-8"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a: object) -> None:
                pass

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/main.html"

    def close(self) -> None:
        self.server.shutdown()
