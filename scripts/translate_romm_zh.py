#!/usr/bin/env python3
"""RomM 遊戲庫批次中文化工具（零外部套件依賴，支援匯出、匯入對照表、與自動翻譯續傳）。

使用範例：
1. 自動翻譯（含中斷續傳快取 zh_cache.json）：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --auto-translate

2. 匯出尚未有中文名稱的遊戲清單：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --export missing.json

3. 匯入自訂 JSON / CSV 中文對照表：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --from-file mapping.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def api_request(
    base_url: str,
    path: str,
    token: str = "",
    method: str = "GET",
    payload: dict | None = None,
) -> dict | list:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_all_roms(base_url: str, token: str, platform_id: int | None = None) -> list[dict]:
    items: list[dict] = []
    offset = 0
    limit = 500
    while True:
        qs = f"/api/roms?limit={limit}&offset={offset}"
        if platform_id is not None:
            qs += f"&platform_id={platform_id}"
        res = api_request(base_url, qs, token=token)
        batch = res.get("items", []) if isinstance(res, dict) else res
        if not batch:
            break
        items.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return items


def clean_title_for_translate(raw: str) -> str:
    # Remove trailing region/tag groups like (USA) (En,Fr) for cleaner translation
    cleaned = re.sub(r"\s*\([^)]*\)", "", raw).strip()
    return cleaned or raw


def translate_zh_tw(text: str) -> str:
    q = urllib.parse.quote(text)
    url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-TW&dt=t&q={q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
    return "".join(parts).strip()


def upload_mapping(
    base_url: str,
    token: str,
    mapping: dict[str, str],
    platform_id: int | None = None,
) -> tuple[int, int]:
    keys = list(mapping.keys())
    total_updated = 0
    total_skipped = 0
    for i in range(0, len(keys), 1000):
        chunk = {k: mapping[k] for k in keys[i : i + 1000]}
        res = api_request(
            base_url,
            "/api/minerva/library/rename-zh",
            token=token,
            method="POST",
            payload={"names": chunk, "platform_id": platform_id},
        )
        if isinstance(res, dict):
            total_updated += int(res.get("updated", 0))
            total_skipped += int(res.get("skipped", 0))
    return total_updated, total_skipped


def load_mapping_file(path: Path) -> dict[str, str]:
    if path.suffix.lower() == ".csv":
        out: dict[str, str] = {}
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            for row in reader:
                if len(row) >= 2 and row[0].strip() and row[1].strip():
                    if row[0].strip().lower() in {"fs_name", "name", "key"}:
                        continue
                    out[row[0].strip()] = row[1].strip()
        return out
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    raise ValueError("JSON 對照表必須是 { \"原檔名\": \"中文名稱\" } 物件格式")


def main() -> None:
    parser = argparse.ArgumentParser(description="RomM 遊戲庫批次中文化工具")
    parser.add_argument("--url", default="http://192.168.0.20:9080", help="RomM 伺服器網址")
    parser.add_argument("--token", required=True, help="RomM API Token（Bearer）")
    parser.add_argument("--platform-id", type=int, default=None, help="只處理指定平台 ID")
    parser.add_argument("--export", type=Path, default=None, help="匯出尚未中文化的遊戲到 JSON 檔")
    parser.add_argument("--from-file", type=Path, default=None, help="從 JSON/CSV 對照表批次套用中文名稱")
    parser.add_argument("--auto-translate", action="store_true", help="自動翻譯並套用繁體中文名稱（支援續傳）")
    parser.add_argument("--cache", type=Path, default=Path("zh_cache.json"), help="翻譯快取檔案路徑")
    parser.add_argument("--delay", type=float, default=0.15, help="自動翻譯每次請求間隔秒數")
    args = parser.parse_args()

    if args.from_file:
        mapping = load_mapping_file(args.from_file)
        print(f"讀取對照表 {len(mapping)} 筆，開始套用到 RomM...")
        updated, skipped = upload_mapping(args.url, args.token, mapping, args.platform_id)
        print(f"完成！已更新 {updated} 款遊戲，略過 {skipped} 款。")
        return

    print("正在從 RomM 讀取遊戲清單...")
    roms = fetch_all_roms(args.url, args.token, args.platform_id)
    missing = [r for r in roms if not CJK_RE.search(r.get("name") or "")]
    print(f"共讀取 {len(roms)} 款遊戲，其中 {len(missing)} 款尚未有中文名稱。")

    if args.export:
        out_map = {
            (r.get("fs_name") or r.get("name")): ""
            for r in missing
            if (r.get("fs_name") or r.get("name"))
        }
        args.export.write_text(json.dumps(out_map, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已匯出 {len(out_map)} 筆待翻譯項目至 {args.export}")
        return

    if args.auto_translate:
        cache: dict[str, str] = {}
        if args.cache.exists():
            cache = json.loads(args.cache.read_text(encoding="utf-8"))

        pending_upload: dict[str, str] = {}
        for idx, rom in enumerate(missing, start=1):
            key = rom.get("fs_name") or rom.get("name") or ""
            if not key:
                continue
            if key in cache and cache[key]:
                pending_upload[key] = cache[key]
                continue
            clean = clean_title_for_translate(rom.get("name") or key)
            try:
                zh = translate_zh_tw(clean)
                if zh:
                    cache[key] = zh
                    pending_upload[key] = zh
            except Exception as exc:
                print(f"[{idx}/{len(missing)}] 翻譯失敗 {clean}: {exc}")
            if idx % 25 == 0:
                args.cache.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"進度：{idx}/{len(missing)}（已快取 {len(cache)} 筆）")
            time.sleep(args.delay)

        args.cache.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        if pending_upload:
            print(f"正在批次寫入 {len(pending_upload)} 筆中文名稱到 RomM...")
            updated, skipped = upload_mapping(args.url, args.token, pending_upload, args.platform_id)
            print(f"完成！已更新 {updated} 款遊戲，略過 {skipped} 款。")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
