#!/usr/bin/env python3
"""
月次のインスタ投稿用 Buffer CSV（フィード・ストーリーズ）を一発で作る。

  1. 月の画像 zip（例: ~/Downloads/202612.zip）を展開
  2. 各画像を macOS Vision で OCR し「今日のラッキー星座（1位）」を読み取る
     （2〜12位に載っていない星座と一致するかで二重チェック）
  3. ストーリーズ用に画像を 9:16（1080x1920、上下白余白）に変換
     （~/Documents/insta_convert/convert_stories.py と同じ処理）
  4. GitHub (akkun5252/insta-image) にアップロード
       main 直下  … ストーリーズ用の 9:16 画像
       feed/      … フィード用の元画像（変換しない）
  5. Buffer 用 CSV を 2 つ出力
       YYYYMM_Buffer_feed.csv   … 定型文＋1位の星座、元画像、毎日 06:00
       YYYYMM_Buffer_story.csv  … 本文なし、9:16 画像、毎日 10:00
     ※ストーリーズは取り込み後に Buffer で各投稿を「Story」に切り替える（CSV では指定できない）

使い方:
  python3 make_buffer.py 202612                 # ~/Downloads/202612.zip を使う
  python3 make_buffer.py 202612 path/to.zip     # zip を指定
  オプション: --no-upload（GitHubに上げない） --out DIR（CSV出力先、既定 ~/Downloads）
"""
import argparse
import base64
import calendar
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
import shutil
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
REPO = "akkun5252/insta-image"
BRANCH = "main"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"
FEED_DIR = "feed/"   # フィード用の元画像（ストーリーズ用の 9:16 画像はリポジトリ直下）
FEED_TIME = "06:00"
STORY_TIME = "10:00"
TARGET_W, TARGET_H = 1080, 1920   # 9:16
BG_COLOR = (255, 255, 255)

ZODIAC = ["おひつじ座", "おうし座", "ふたご座", "かに座", "しし座", "おとめ座",
          "てんびん座", "さそり座", "いて座", "やぎ座", "みずがめ座", "うお座"]

FEED_TEMPLATE = (
    "@uranai_everyday　今日の運勢は1位は？\n"
    "✼✼「{sign}」✼✼\n"
    "✼✼　お誕生日の方おめでとうございます♪　✼✼\n"
    "••┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈••\n"
    "@uranai_everyday は占いで人生を豊かにをコンセプトに毎日情報発信中✨\n"
    "よかったらフォロー、保存して下さい♪\n"
    "ハッピーなコメントもお待ちしてます😊\n"
    "••┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈••\n"
    "#毎日の12星座ランキング #占い #今日の運勢 #星座占い #お誕生日占い #12星座占い\n"
    "#占いランキング #占い好き #当たる占い"
)


def die(msg):
    print(f"エラー: {msg}", file=sys.stderr)
    sys.exit(1)


# ---------- 1. zip 展開 ----------
def extract_images(zip_path: Path, year: int, month: int, workdir: Path) -> dict:
    days = calendar.monthrange(year, month)[1]
    expected = {f"{month:02d}.{d:02d}.jpg": d for d in range(1, days + 1)}
    found = {}
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = Path(info.filename).name
            if info.is_dir() or name.startswith("._") or name not in expected:
                continue
            dest = workdir / name
            dest.write_bytes(z.read(info))
            found[name] = dest
    missing = sorted(set(expected) - set(found))
    if missing:
        die(f"zip に次の画像がありません: {', '.join(missing)}")
    return dict(sorted(found.items()))


# ---------- 2. OCR ----------
def ocr(paths):
    out = subprocess.run(["swift", str(HERE / "ocr.swift"), *map(str, paths)],
                         capture_output=True, text=True, check=True).stdout
    result, cur = {}, None
    for line in out.splitlines():
        if line.startswith("### "):
            cur = line[4:]
            result[cur] = []
        elif cur:
            parts = line.split("\t", 2)
            if len(parts) == 3:
                result[cur].append((float(parts[0]), float(parts[1]), parts[2]))
    return result


def _plain(text):
    # 濁点・半濁点を落として比較（OCR の「みすがめ座」などの揺れを吸収）
    t = unicodedata.normalize("NFD", text)
    return "".join(c for c in t if c not in "\u3099\u309a").replace(" ", "")


def find_sign(text):
    # 長い名前から照合（「いて座」が他に含まれる誤判定を避ける）
    t = _plain(text)
    for s in sorted(ZODIAC, key=len, reverse=True):
        if _plain(s) in t:
            return s
    return None


def detect_first(lines, month, day):
    """1位の星座を読み取る。位置は「ラッキー星座は」の行を基準にする（余白付き画像にも対応）"""
    anchor = min((y for y, x, t in lines if "星座は" in t or "ラッキー" in t), default=None)
    first = lead = None
    if anchor is not None:
        # バナー「今日のラッキー星座は ○○座」
        first = next((s for y, x, t in lines
                      if abs(y - anchor) < 0.04 and "、" not in t and (s := find_sign(t))), None)
    # 本文「今日の○○座は、…」の一番上 = 1位（一番下は12位）
    leads = sorted((y, s) for y, x, t in lines
                   if "は、" in t and t.startswith("今日の") and (s := find_sign(t[:9])))
    if leads:
        lead = leads[0][1]
    # 2〜12位のラベル（星座名だけの短い行、バナーより下）
    labels = {s for y, x, t in lines
              if (anchor is None or y > anchor + 0.05) and len(t.strip()) <= 7 and (s := find_sign(t))}
    rest = set(ZODIAC) - labels
    by_elim = rest.pop() if len(rest) == 1 else None
    date_ok = any(f"{month:02d}/{day:02d}" in t.replace(" ", "") for y, x, t in lines)

    # バナー・本文・消去法のうち 2 つ以上が読めて、食い違いがなければ OK
    sources = {"バナー": first, "本文": lead, "消去法": by_elim}
    found = {k: v for k, v in sources.items() if v}
    problems = []
    if len(set(found.values())) > 1:
        problems.append("読み取りが食い違い（" + "、".join(f"{k}:{v}" for k, v in found.items()) + "）")
    elif len(found) < 2:
        problems.append("確認できた読み取りが1つ以下（" + "、".join(f"{k}:{v}" for k, v in found.items()) + "）")
    if not date_ok:
        problems.append("画像内の日付がファイル名と一致しない")
    sign = first or lead or by_elim
    return sign, len(found) == 3, problems


# ---------- 3. 9:16 変換 ----------
def convert_story(src: Path, dest: Path):
    """convert_stories.py と同じ: 横幅1080にリサイズし、1080x1920の白キャンバス中央に配置"""
    img = Image.open(src)
    new_h = int(TARGET_W * (img.height / img.width))
    resized = img.resize((TARGET_W, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (TARGET_W, TARGET_H), BG_COLOR)
    canvas.paste(resized, (0, (TARGET_H - new_h) // 2))
    canvas.save(dest, quality=95)


# ---------- 4. GitHub アップロード ----------
def gh_api(*args, input_data=None):
    r = subprocess.run(["gh", "api", *args], input=input_data,
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def upload(images: dict, prefix: str = ""):
    code, out, err = gh_api(f"repos/{REPO}/contents/{prefix.rstrip('/')}?ref={BRANCH}")
    if code != 0 and not prefix:
        die(f"GitHub リポジトリ一覧の取得に失敗: {err.strip()}")
    remote = {f["name"]: f["sha"] for f in json.loads(out)} if code == 0 else {}
    for name, path in images.items():
        data = path.read_bytes()
        if remote.get(name) == git_blob_sha(data):
            print(f"  {name}: 同一ファイルあり（スキップ）")
            continue
        body = {"message": f"Add {name}", "branch": BRANCH,
                "content": base64.b64encode(data).decode()}
        if name in remote:
            body["sha"] = remote[name]
        code, _, err = gh_api("-X", "PUT", f"repos/{REPO}/contents/{prefix}{name}",
                              "--input", "-", input_data=json.dumps(body))
        if code != 0:
            die(f"{prefix}{name} のアップロードに失敗: {err.strip()}")
        print(f"  {prefix}{name}: {'更新' if name in remote else 'アップロード'}")


def check_public(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


# ---------- 5. CSV 出力 ----------
def write_csv(path: Path, rows):
    # Google スプレッドシートの CSV 書き出しと同じ形式（CRLF・最終行に改行なし）
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Text", "Image URL", "Tags", "Posting Time"])
    w.writerows(rows)
    path.write_bytes(buf.getvalue().removesuffix("\r\n").encode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("yyyymm", help="対象月（例: 202612）")
    ap.add_argument("zip", nargs="?", help="画像 zip（省略時 ~/Downloads/YYYYMM.zip）")
    ap.add_argument("--out", default=str(Path.home() / "Downloads"), help="CSV 出力先")
    ap.add_argument("--no-upload", action="store_true", help="GitHub へのアップロードをしない")
    a = ap.parse_args()

    if not re.fullmatch(r"\d{6}", a.yyyymm):
        die("対象月は YYYYMM 形式で指定してください（例: 202612）")
    year, month = int(a.yyyymm[:4]), int(a.yyyymm[4:])
    zip_path = Path(a.zip or Path.home() / "Downloads" / f"{a.yyyymm}.zip").expanduser()
    if not zip_path.exists():
        die(f"zip が見つかりません: {zip_path}\nGoogleドライブから {a.yyyymm}.zip をダウンロードしてください。")

    with tempfile.TemporaryDirectory() as tmp:
        print(f"[1/5] 展開: {zip_path}")
        images = extract_images(zip_path, year, month, Path(tmp))
        print(f"  {len(images)} 枚")

        print("[2/5] 1位の星座を読み取り中（OCR）…")
        texts = ocr(images.values())
        firsts, warnings = {}, []
        for name, path in images.items():
            day = int(name[3:5])
            sign, verified, problems = detect_first(texts[str(path)], month, day)
            if not sign:
                die(f"{name}: 1位の星座を判定できません（{'; '.join(problems)}）")
            firsts[name] = sign
            mark = "✓" if verified and not problems else "?"
            print(f"  {mark} {name}  {sign}" + (f"   ← {'; '.join(problems)}" if problems else ""))
            if problems:
                warnings.append(f"{name}: {'; '.join(problems)}")
        if warnings:
            die("読み取り結果に不一致があります。画像を確認してください:\n  " + "\n  ".join(warnings))

        print(f"[3/5] 9:16（{TARGET_W}x{TARGET_H}）に変換")
        conv_dir = Path(a.out).expanduser() / f"{a.yyyymm}_images"
        conv_dir.mkdir(parents=True, exist_ok=True)
        converted = {}
        for name, path in images.items():
            convert_story(path, conv_dir / name)
            converted[name] = conv_dir / name
        print(f"  {conv_dir}")
        # フィードは元画像のまま（11月までの手動運用と同じ。9:16 はフィードの縦横比 4:5 を超えるため）
        feed_dir = Path(a.out).expanduser() / f"{a.yyyymm}_feed"
        feed_dir.mkdir(parents=True, exist_ok=True)
        originals = {}
        for name, path in images.items():
            shutil.copyfile(path, feed_dir / name)
            originals[name] = feed_dir / name

        if a.no_upload:
            print("[4/5] GitHub アップロード: スキップ（--no-upload）")
        else:
            print(f"[4/5] GitHub ({REPO}) へアップロード")
            upload(converted)
            upload(originals, FEED_DIR)

    print("[5/5] CSV 出力")
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    feed, story = [], []
    for name, sign in firsts.items():
        date = f"{year}-{month:02d}-{name[3:5]}"
        feed.append([FEED_TEMPLATE.format(sign=sign), RAW_BASE + FEED_DIR + name, "", f"{date} {FEED_TIME}"])
        story.append(["", RAW_BASE + name, "", f"{date} {STORY_TIME}"])
    feed_path = out / f"{a.yyyymm}_Buffer_feed.csv"
    story_path = out / f"{a.yyyymm}_Buffer_story.csv"
    write_csv(feed_path, feed)
    write_csv(story_path, story)
    print(f"  {feed_path}\n  {story_path}")

    sample = RAW_BASE + next(iter(firsts))
    if not check_public(sample):
        print(f"\n⚠ 画像URLに外部からアクセスできません: {sample}\n"
              f"  Buffer に取り込む前にリポジトリを公開してください:\n"
              f"    gh repo edit {REPO} --visibility public --accept-visibility-change-consequences\n"
              f"  取り込み後に非公開へ戻す:\n"
              f"    gh repo edit {REPO} --visibility private --accept-visibility-change-consequences")
    print("\n完了")


if __name__ == "__main__":
    main()
