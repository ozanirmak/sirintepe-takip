import re, sys, time, random, sqlite3, csv, os, datetime as dt
import requests
from bs4 import BeautifulSoup

BASE = "https://www.emlakjet.com"
MAHALLE = "eskisehir-tepebasi-sirintepe-mahallesi"
KAYNAKLAR = [("satilik", f"{BASE}/satilik-daire/{MAHALLE}", 2_500_000),
             ("kiralik", f"{BASE}/kiralik-daire/{MAHALLE}", None)]
HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
DB = os.path.join(HERE, "data", "ilanlar.db")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
     "Accept-Language": "tr-TR,tr;q=0.9"}
ID = re.compile(r"/ilan/.+-(\d{6,10})/?$")
PRICE = re.compile(r"([\d.]{4,})\s*₺")
DATE = re.compile(r"\d{2}\.\d{2}\.\d{4}")
ODA = re.compile(r"(\d+\+\d|\d+\s*Oda|Stüdyo)")
M2 = re.compile(r"(\d+)\s*m²")
KAT = re.compile(r"((?:\d+\.\s*Kat)|Zemin Kat|Bodrum Kat|Bahçe Katı|Çatı Katı|Giriş Kat)")

def bar(done, total, msg):
    w = 30; f = int(w * done / max(total, 1))
    sys.stdout.write(f"\r[{'#'*f}{'-'*(w-f)}] %{int(100*done/max(total,1)):3d}  {msg:<60}")
    sys.stdout.flush()

def parse(html):
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        m = ID.search(a["href"].split("?")[0])
        if not m or m.group(1) in seen: continue
        node, text = a, ""
        for _ in range(7):
            node = node.parent
            if node is None: break
            text = node.get_text(" ", strip=True)
            if PRICE.search(text) and DATE.search(text): break
        else:
            continue
        if node is None: continue
        pm = PRICE.search(text)
        if not pm: continue
        seen.add(m.group(1))
        href = a["href"].split("?")[0]
        out.append(dict(no=m.group(1), url=href if href.startswith("http") else BASE + href,
            baslik=(a.get("title") or a.get_text(" ", strip=True))[:200],
            fiyat=int(pm.group(1).replace(".", "")),
            oda=(ODA.search(text) or [None, ""])[1].replace(" ", ""),
            m2=int((M2.search(text) or [0, 0])[1] or 0),
            kat=(KAT.search(text) or [None, ""])[1],
            tarih=(DATE.search(text) or [""])[0]))
    return out, soup

def cek(tip, url, ust, ses, ilerleme):
    sonuc, sayfa, toplam = [], 1, 1
    while sayfa <= toplam:
        r = ses.get(url, params={"sayfa": sayfa} if sayfa > 1 else None, headers=H, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"{tip}: sayfa {sayfa} HTTP {r.status_code}")
        if "sayfa=" not in r.url and sayfa == 1 and "/ilan/" not in r.text:
            open(os.path.join(HERE, f"debug_{tip}.html"), "w", encoding="utf-8").write(r.text)
        ilanlar, soup = parse(r.text)
        mt = re.search(r"Toplam\s+(\d+)\s+sayfa", soup.get_text(" ", strip=True))
        if mt: toplam = int(mt.group(1))
        if not ilanlar and sayfa == 1:
            open(os.path.join(HERE, f"debug_{tip}.html"), "w", encoding="utf-8").write(r.text)
        sonuc += ilanlar
        ilerleme(f"{tip} sayfa {sayfa}/{toplam}: {len(sonuc)} ilan")
        sayfa += 1
        time.sleep(random.uniform(3, 6))
    if ust: sonuc = [x for x in sonuc if x["fiyat"] <= ust]
    return sonuc, toplam

def main():
    t0 = time.time(); bugun = dt.date.today().isoformat()
    db = sqlite3.connect(DB)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS ilan(no TEXT PRIMARY KEY, tip TEXT, url TEXT, baslik TEXT, oda TEXT, m2 INT, kat TEXT,
      ilan_tarihi TEXT, ilk_gorulme TEXT, son_gorulme TEXT, aktif INT, ilk_fiyat INT, son_fiyat INT, kapanma TEXT);
    CREATE TABLE IF NOT EXISTS fiyat(no TEXT, tarih TEXT, fiyat INT, UNIQUE(no, tarih));
    CREATE TABLE IF NOT EXISTS ozet(tarih TEXT, tip TEXT, oda TEXT, adet INT, medyan_fiyat INT, medyan_m2_fiyat INT, medyan_yas INT, UNIQUE(tarih,tip,oda));
    CREATE TABLE IF NOT EXISTS piyasa(tarih TEXT, tip TEXT, m2_fiyat INT, yillik_degisim REAL, ort_fiyat INT, UNIQUE(tarih,tip));
    CREATE TABLE IF NOT EXISTS calisma(tarih TEXT, tip TEXT, ilan INT, yeni INT, kapanan INT, sure_sn REAL);""")
    ses = requests.Session()
    print("Sirintepe ilan takibi basliyor\n")
    adim = [0]; toplam_adim = 12
    def ilerleme(msg):
        adim[0] += 1; bar(min(adim[0], toplam_adim), toplam_adim, msg)
    bugun_liste = {}
    for tip, url, ust in KAYNAKLAR:
        ts = time.time()
        try:
            ilanlar, _ = cek(tip, url, ust, ses, ilerleme)
        except Exception as e:
            print(f"\nHATA ({tip}): {e}\nKayit degistirilmedi."); continue
        if not ilanlar:
            print(f"\nUYARI ({tip}): hic ilan okunamadi, debug_{tip}.html kaydedildi. Kayit degistirilmedi."); continue
        bugun_liste[tip] = ilanlar
        simdi = {x["no"] for x in ilanlar}; yeni = 0
        for x in ilanlar:
            row = db.execute("SELECT son_fiyat FROM ilan WHERE no=?", (x["no"],)).fetchone()
            if row is None:
                yeni += 1
                db.execute("INSERT INTO ilan VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?,NULL)",
                  (x["no"], tip, x["url"], x["baslik"], x["oda"], x["m2"], x["kat"], x["tarih"], bugun, bugun, x["fiyat"], x["fiyat"]))
            else:
                db.execute("UPDATE ilan SET son_gorulme=?, aktif=1, kapanma=NULL, son_fiyat=?, baslik=? WHERE no=?",
                           (bugun, x["fiyat"], x["baslik"], x["no"]))
            db.execute("INSERT OR REPLACE INTO fiyat VALUES(?,?,?)", (x["no"], bugun, x["fiyat"]))
        kap = 0
        for (no,) in db.execute("SELECT no FROM ilan WHERE tip=? AND aktif=1", (tip,)).fetchall():
            if no not in simdi:
                db.execute("UPDATE ilan SET aktif=0, kapanma=? WHERE no=?", (bugun, no)); kap += 1
        db.execute("INSERT INTO calisma VALUES(?,?,?,?,?,?)", (bugun, tip, len(ilanlar), yeni, kap, round(time.time()-ts, 1)))
        db.commit()
        print(f"\n{tip}: {len(ilanlar)} ilan, {yeni} yeni, {kap} kapanan, {time.time()-ts:.0f} sn")
    import statistics as st
    for tip, liste in bugun_liste.items():
        for oda in ("1+1", "2+0", "2+1", "3+1"):
            x = [i for i in liste if i["oda"] == oda]
            if not x: continue
            yas = []
            for i in x:
                try: yas.append((dt.date.today() - dt.datetime.strptime(i["tarih"], "%d.%m.%Y").date()).days)
                except Exception: pass
            m2 = [i["fiyat"] / i["m2"] for i in x if i["m2"]]
            db.execute("INSERT OR REPLACE INTO ozet VALUES(?,?,?,?,?,?,?)", (bugun, tip, oda, len(x),
                int(st.median(i["fiyat"] for i in x)), int(st.median(m2)) if m2 else 0, int(st.median(yas)) if yas else 0))
    for tip, yol_p in (("satilik", "satilik-daire"), ("kiralik", "kiralik-daire")):
        try:
            r = ses.get(f"{BASE}/emlak-piyasasi/{yol_p}/{MAHALLE}", headers=H, timeout=30)
            t = BeautifulSoup(r.text, "lxml").get_text(" ", strip=True)
            a = re.search(r"([\d.]+)\s*₺/m²", t); b = re.search(r"Yıllık Değişim\s*([+-]?[\d.,]+)\s*%", t)
            c = re.search(r"Ortalama (?:Fiyat|Kira)\s*₺\s*([\d.]+)", t)
            if a:
                db.execute("INSERT OR REPLACE INTO piyasa VALUES(?,?,?,?,?)", (bugun, tip, int(a.group(1).replace(".", "")),
                    float(b.group(1).replace(",", ".")) if b else None, int(c.group(1).replace(".", "")) if c else None))
            else:
                print(f"\nUYARI: {tip} piyasa sayfasi okunamadi")
        except Exception as e:
            print(f"\nUYARI: {tip} piyasa hatasi: {e}")
    db.commit()
    for ad in ("ozet", "piyasa"):
        with open(os.path.join(HERE, "data", ad + ".csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f); cur = db.execute(f"SELECT * FROM {ad} ORDER BY tarih, tip"); w.writerow([d[0] for d in cur.description]); w.writerows(cur)
    yol = os.path.join(HERE, "data", "ilanlar.csv")
    with open(yol, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); cur = db.execute("""SELECT no,tip,oda,m2,kat,son_fiyat,ilk_fiyat,ilan_tarihi,ilk_gorulme,son_gorulme,aktif,kapanma,
          CAST(julianday(COALESCE(kapanma,date('now')))-julianday(ilk_gorulme) AS INT) AS gun, url, baslik FROM ilan ORDER BY tip,aktif DESC,son_fiyat""")
        w.writerow([d[0] for d in cur.description]); w.writerows(cur)
    bar(toplam_adim, toplam_adim, "bitti")
    print(f"\n\nTAMAMLANDI. Toplam sure: {time.time()-t0:.0f} sn\nVeritabani: {DB}\nTablo: {yol}")

if __name__ == "__main__":
    main()
