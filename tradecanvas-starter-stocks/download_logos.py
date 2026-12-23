import json
import os
import re
import requests

# --- НАСТРОЙКИ ---
HERE = os.path.dirname(os.path.abspath(__file__))
LOGOS_DIR = os.path.join(HERE, "public", "logos")
# Сертификат сайта Мосбиржи выпущен российским УЦ, которого нет в стандартном списке
MOEX_CA = os.path.join(HERE, "..", "mcp_over_quik", "mcp_over_webquik-main", "certs", "russian-trusted-ca.pem")
TICKERS_TO_DOWNLOAD = []


# -----------------

def normalize_name(name):
    name = re.sub(r'[\s-]+(ао|ап|п)$', '', name.strip().lower())  # "АЛРОСА ао" -> "алроса"
    return re.sub(r'[^a-zа-яё0-9]', '', name)


def brand_names(logo):
    return {normalize_name(logo.get(key) or "") for key in ("name", "alt_name", "name_en", "alt_name_en")}


def main():
    os.makedirs(LOGOS_DIR, exist_ok=True)
    print(f"Папка {LOGOS_DIR} готова.")

    print("Загрузка каталога logos.json...")
    try:
        res = requests.get("https://trace-logos.ru/logos.json", timeout=30)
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
        moex_res = requests.get(url, timeout=30, verify=MOEX_CA)
        moex_res.raise_for_status()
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

        # Название должно совпасть целиком: по части слова "Мосэнерго" получал логотип "ЭН+"
        for logo in logos:
            if search_name and not logo.get("comingSoon") and search_name in brand_names(logo):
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
                    img_res = requests.get(logo_url, timeout=15)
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
