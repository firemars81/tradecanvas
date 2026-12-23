import json
import os
import requests
import re
import urllib3

# Отключаем предупреждения об SSL
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- НАСТРОЙКИ ---
LOGOS_DIR = "public/logos"
TICKERS_TO_DOWNLOAD = []


# -----------------

def normalize_name(name):
    name = name.lower()
    name = re.sub(r'[^a-zа-я0-9]', '', name)
    return name


def main():
    os.makedirs(LOGOS_DIR, exist_ok=True)
    print(f"Папка {LOGOS_DIR} готова.")

    print("Загрузка каталога logos.json...")
    try:
        # Для trace-logos тоже отключаем проверку на всякий случай
        res = requests.get("https://trace-logos.ru/logos.json", timeout=30,
                           verify=False)
        res.raise_for_status()
        data = res.json()
        logos = data.get("logos", [])
        print(f"Загружено {len(logos)} брендов.")
    except Exception as e:
        print(f"Ошибка загрузки каталога: {e}")
        return

    print("Загрузка списка тикеров MOEX...")
    try:
        url = 'https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities.json?iss.meta=off'
        # ВОТ ГЛАВНОЕ ИСПРАВЛЕНИЕ: verify=False
        moex_res = requests.get(url, timeout=30, verify=False)
        moex_data = moex_res.json()
        cols = moex_data['securities']['columns']
        sec_idx = cols.index('SECID')
        name_idx = cols.index('SHORTNAME')

        moex_stocks = {}
        for row in moex_data['securities']['data']:
            ticker = row[sec_idx]
            short_name = row[name_idx]
            moex_stocks[ticker] = short_name
        print(f"Загружено {len(moex_stocks)} тикеров с MOEX.")
    except Exception as e:
        print(f"Ошибка загрузки тикеров MOEX: {e}")
        moex_stocks = {}

    downloaded = 0
    for ticker, short_name in moex_stocks.items():
        if TICKERS_TO_DOWNLOAD and ticker not in TICKERS_TO_DOWNLOAD:
            continue

        found_logo = None
        search_name = normalize_name(short_name)

        # 1. Ищем по названию бренда
        for logo in logos:
            logo_name_norm = normalize_name(logo.get("name", ""))
            if (logo_name_norm in search_name) or (
                    search_name in logo_name_norm):
                found_logo = logo
                break

        # 2. Если не нашли, ищем по слагу (тикеру)
        if not found_logo:
            for logo in logos:
                if logo.get("slug", "").upper() == ticker:
                    found_logo = logo
                    break

        if found_logo:
            svg_url = found_logo.get("svgUrl")
            png_url = found_logo.get("pngUrl")
            logo_url = svg_url or png_url

            if logo_url:
                ext = "svg" if svg_url else "png"
                file_path = os.path.join(LOGOS_DIR, f"{ticker}.{ext}")

                if os.path.exists(file_path):
                    print(f"[{ticker}] Уже есть: {file_path}")
                    continue

                try:
                    print(f"[{ticker}] Скачиваем: {logo_url}")
                    # И для картинок тоже отключаем проверку
                    img_res = requests.get(logo_url, timeout=15, verify=False)
                    img_res.raise_for_status()
                    with open(file_path, "wb") as f:
                        f.write(img_res.content)
                    downloaded += 1
                except Exception as e:
                    print(f"[{ticker}] Ошибка скачивания: {e}")
            else:
                print(f"[{ticker}] Найден бренд, но нет ссылки на картинку.")

    print(f"\nГотово! Скачано новых логотипов: {downloaded}")


if __name__ == "__main__":
    main()