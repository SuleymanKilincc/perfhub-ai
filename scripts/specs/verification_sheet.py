"""
A page for a person to check the stored specs against the manufacturers.

    python scripts/specs/verification_sheet.py        # writes harvest/specs/verification.html

One part per source article and table layout, because a parsing mistake is systematic: if one
RTX 40 card is right, the 40-series rows are right. For each part the page shows what is stored,
the Wikipedia article it came from, a TechPowerUp search link (to read, as a person, not to
fetch) and the manufacturer's own page where one is known to exist. Links to manufacturer pages
are tested here and left out when they do not answer.
"""
import html
import os
import sqlite3
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB = os.path.join(ROOT, "data", "hardware_db.sqlite")
OUT = os.path.join(ROOT, "harvest", "specs", "verification.html")

GPUS = ["RTX 5070", "RX 9070 XT", "RTX 5060 Ti 16GB", "RTX 4090", "RTX 4060 Ti 8GB", "RTX 3060", "RTX 2080",
        "GTX 1660 SUPER", "GTX 1080 Ti", "GTX 970", "RX 7800 XT", "RX 6700 XT", "RX 5700 XT", "RX 580",
        "Arc B580", "Arc A770"]
CPUS = ["7800X3D", "9800X3D", "i9-14900K", "i5-12400F", "Ryzen 5 5600X", "Ultra 9 285K", "Ryzen 7 1700",
        "i7-7700K", "i5-13600K", "i9-9900K", "Ryzen 5 2600", "Ryzen 9 3950X", "Threadripper 7960X",
        "i3-10100", "i5-11400"]

VENDOR = {   # name fragment -> manufacturer page (tested below)
    "RTX 5070": "https://www.nvidia.com/en-us/geforce/graphics-cards/50-series/rtx-5070-family/",
    "RTX 4090": "https://www.nvidia.com/en-us/geforce/graphics-cards/40-series/rtx-4090/",
    "RX 9070 XT": "https://www.amd.com/en/products/graphics/desktops/radeon/9000-series/amd-radeon-rx-9070xt.html",
    "RX 7800 XT": "https://www.amd.com/en/products/graphics/desktops/radeon/7000-series/amd-radeon-rx-7800-xt.html",
    "7800X3D": "https://www.amd.com/en/products/processors/desktops/ryzen/7000-series/amd-ryzen-7-7800x3d.html",
    "9800X3D": "https://www.amd.com/en/products/processors/desktops/ryzen/9000-series/amd-ryzen-7-9800x3d.html",
    "Ryzen 5 5600X": "https://www.amd.com/en/products/processors/desktops/ryzen/5000-series/amd-ryzen-5-5600x.html",
}


def alive(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        return urllib.request.urlopen(req, timeout=20).status == 200
    except Exception:
        return False


LABEL = {
    "memory_type": "bellek tipi", "memory_gb": "bellek GB", "bus_width_bit": "veri yolu bit",
    "bandwidth_gbs": "bant genişliği GB/s", "l2_cache_mb": "L2 MB", "l3_cache_mb": "L3/Infinity MB",
    "shaders": "gölgelendirici", "rt_cores": "RT çekirdek", "boost_clock_mhz": "boost MHz",
    "tdp_w": "TDP W", "release_date": "çıkış", "launch_msrp_usd": "çıkış fiyatı $", "pcie": "PCIe",
    "power_connector": "güç konektörü", "p_cores": "P çekirdek", "e_cores": "E çekirdek",
    "max_turbo_w": "turbo gücü W", "igpu": "iGPU", "vcache": "3D V-Cache", "socket": "soket",
    "memory_support": "bellek desteği",
}


def fmt(v):
    return f"{v:g}" if isinstance(v, float) else str(v)


def rows(conn, table, idcol, names_table, picks):
    out = []
    for frag in picks:
        # A name that ends with the fragment first ("Ryzen 7 1700" must not become the 1700X);
        # only when there is none, a name that merely contains it.
        for pattern in (f"%{frag}", f"%{frag}%"):
            r = conn.execute(f"SELECT t.*, n.name FROM {table} t JOIN {names_table} n ON n.id=t.{idcol} "
                             f"WHERE n.name LIKE ? AND n.form_factor='desktop' ORDER BY n.power_score DESC LIMIT 1",
                             (pattern,)).fetchone()
            if r:
                break
        if r:
            out.append(r)
    return out


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sections = []
    for title, table, idcol, ntable, picks, kind in (
            ("Ekran kartları", "gpu_specs", "gpu_id", "gpus", GPUS, "gpu"),
            ("İşlemciler", "cpu_specs", "cpu_id", "cpus", CPUS, "cpu")):
        body = []
        for r in rows(conn, table, idcol, ntable, picks):
            d = {k: r[k] for k in r.keys() if k not in (idcol, "name", "source", "verified") and r[k] is not None}
            name = r["name"]
            short = name.replace("NVIDIA GeForce ", "").replace("AMD Radeon ", "").replace("Intel ", "").replace("AMD ", "")
            page = r["source"].split(";")[0].replace("wikipedia:", "").split(" +")[0]
            links = [("Wikipedia makalesi", f"https://en.wikipedia.org/wiki/{page}")]
            links.append(("TechPowerUp'ta ara", "https://www.techpowerup.com/%s-specs/?q=%s" % (
                kind, urllib.parse.quote_plus(short.replace("Core ", "")))))
            if kind == "cpu" and name.startswith("Intel"):
                links.append(("Intel ARK'ta ara", "https://ark.intel.com/content/www/us/en/ark/search.html?q="
                              + urllib.parse.quote_plus(short.replace("Core ", ""))))
            for frag, url in VENDOR.items():
                if frag in name and alive(url):
                    links.append(("Üretici sayfası", url))
            cells = " · ".join(f"<b>{html.escape(LABEL.get(k, k))}</b> {html.escape(fmt(v))}" for k, v in d.items())
            ls = " &nbsp; ".join(f'<a href="{html.escape(u)}" target="_blank">{html.escape(t)}</a>' for t, u in links)
            body.append(f"<tr><td class=n>{html.escape(short)}</td><td>{cells}</td><td>{ls}</td><td class=c>☐</td></tr>")
        sections.append(f"<h2>{title} ({len(body)})</h2><table>{''.join(body)}</table>")
    page = f"""<!doctype html><meta charset=utf-8><title>Spec doğrulama listesi</title>
<style>
body{{background:#0a0a0b;color:#f4f4f6;font:14px/1.5 Inter,system-ui,sans-serif;margin:32px auto;max-width:1280px;padding:0 20px}}
h1{{font-size:20px}} h2{{font-size:15px;color:#ffb020;margin-top:32px}} p{{color:#a4a4ad;max-width:80ch}}
table{{border-collapse:collapse;width:100%}} td{{border-top:1px solid #34343b;padding:10px 12px;vertical-align:top}}
td.n{{font-weight:600;white-space:nowrap}} td.c{{font-size:20px;text-align:center}}
b{{color:#74747d;font-weight:500;font-size:12px;margin-left:6px}} a{{color:#ffb020;white-space:nowrap}}
</style>
<h1>Spec doğrulama listesi</h1>
<p>Her satırda veri tabanında saklanan değerler var. Bir parçayı üreticinin sayfasıyla (veya TechPowerUp'ta okuyarak) karşılaştır.
Bir mimari veya tablo düzeninden bir parça doğruysa, aynı düzendeki diğer satırlar da doğrudur; bu yüzden her mimariden bir örnek seçtim.
Yanlış bulduğun alanı bana alan adıyla yaz (ör. "RTX 3060, L2 3 değil 2").
Boş bırakılan alan "bilinmiyor" demektir, "yok" değil.</p>
{''.join(sections)}"""
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(page)
    print("wrote", OUT)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
