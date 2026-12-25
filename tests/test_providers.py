import json

from currency_bot.models import SourceConfig
from currency_bot.providers.base import detect_source_from_input
from currency_bot.providers.minfin import (
    parse_minfin_auction_html,
    parse_minfin_currency_html,
)
from currency_bot.providers.website import parse_generic_website_html


def test_detect_source_from_input():
    tg = detect_source_from_input("@obmen24Lviv")
    assert tg.kind == "telegram"
    assert tg.url == "https://t.me/obmen24Lviv"

    tg2 = detect_source_from_input("https://t.me/s/obmen24Lviv", custom_name="Обмін 24")
    assert tg2.kind == "telegram"
    assert tg2.name == "Обмін 24"

    auc = detect_source_from_input("https://minfin.com.ua/ua/currency/auction/usd/buy/lvov/")
    assert auc.kind == "minfin_auction"
    assert auc.city == "Львів"
    assert "USD" in auc.name

    cur = detect_source_from_input("https://minfin.com.ua/ua/currency/usd/")
    assert cur.kind == "minfin_currency"
    assert "USD" in cur.name

    web = detect_source_from_input("https://example.com/rates", custom_name="My Exchanger")
    assert web.kind == "website"
    assert web.name == "My Exchanger"


def test_parse_minfin_auction_html():
    payload = {
        "props": {
            "initialState": {
                "currencyRates": {
                    "currencyRate": {
                        "currency": "usd",
                        "lastUpdated": "2026-12-25T14:00:00+00:00",
                        "rateBuy": "44,90",
                        "rateSell": "45,15",
                    }
                },
                "operations": {
                    "operations": [
                        {
                            "type": "exchanger",
                            "address": "вул. Василя Стефаника 15",
                            "city": {"name": "Львів"},
                            "office": {"name": "ОБМІН24"},
                            "rate": {
                                "buy": {"raw": 44.95},
                                "sell": {"raw": 45.10},
                            },
                            "updated": "2026-12-25T14:15:00+00:00",
                        },
                        {
                            "type": "exchanger",
                            "address": "вул. Личаківська 4",
                            "city": {"name": "Львів"},
                            "office": {"name": "ГАРАНТ"},
                            "rate": {
                                "buy": {"raw": 44.85},
                                "sell": {"raw": 45.20},
                            },
                            "updated": "2026-12-25T14:10:00+00:00",
                        },
                        {
                            "type": "buy",
                            "address": "Центр",
                            "city": {"name": "Львів"},
                            "office": None,
                            "rate": "45,00",
                            "updated": "2026-12-25T14:12:00+00:00",
                        },
                    ]
                },
            }
        }
    }
    html = f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></body></html>'
    src = SourceConfig(
        id="minfin_auction_lviv_usd",
        name="Мінфін Аукціон — Львів (USD)",
        kind="minfin_auction",
        url="https://minfin.com.ua/ua/currency/auction/usd/buy/lvov/",
        city="Львів",
    )
    upd = parse_minfin_auction_html(html, src)
    assert upd is not None
    assert upd.rates["USD"].buy == 44.9
    assert upd.rates["USD"].sell == 45.15
    assert len(upd.offers) == 3
    assert any(o.entity == "ОБМІН24" and "Стефаника 15" in o.location for o in upd.offers)


def test_parse_minfin_currency_html():
    html = """
    <html><body>
      <table>
        <tr><th>Валюта</th><th>Купівля</th><th>Продаж</th><th>Курс НБУ</th></tr>
        <tr><td>USD</td><td>44,72 -0.04</td><td>45,26 -0.02</td><td>44,9557 -0.03</td></tr>
      </table>
      <table>
        <tr><th>Валюта</th><th>Купівля</th><th>Продаж</th></tr>
        <tr><td>USD</td><td>44,90 0.00</td><td>45,14 0.01</td></tr>
      </table>
      <table>
        <tr><th>Банки</th><th>В касах банків</th><th>При оплаті карткою</th><th>Час оновлення</th></tr>
        <tr><td>Приватбанк</td><td>44,60 / 45,20</td><td>44,75 / 45,25</td><td>25 грудня 14:01</td></tr>
        <tr><td>Ощадбанк</td><td>44,70 / 45,28</td><td>44,75 / 45,30</td><td>25 грудня 14:02</td></tr>
      </table>
      <table>
        <tr><th>Валюта</th><th>Купівля</th><th>Продаж</th></tr>
        <tr><td>USD</td><td>44,8000 -0.11 Зміна до закриття попереднього дня</td><td>44,8300 -0.11 Зміна до закриття попереднього дня</td></tr>
      </table>
    </body></html>
    """
    src = SourceConfig(
        id="minfin_usd",
        name="Мінфін USD",
        kind="minfin_currency",
        url="https://minfin.com.ua/ua/currency/usd/",
    )
    upd = parse_minfin_currency_html(html, src)
    assert upd is not None
    # Cash market preferred as primary
    assert upd.rates["USD"].buy == 44.90
    assert upd.rates["USD"].sell == 45.14
    nbu = [o for o in upd.offers if o.category == "nbu"]
    assert len(nbu) == 1 and nbu[0].buy == 44.9557
    banks = [o for o in upd.offers if o.category == "bank_cash"]
    assert {b.entity for b in banks} == {"Приватбанк", "Ощадбанк"}


def test_parse_generic_website_html():
    html = """
    <html><body>
      <table>
        <tr><th>Валюта</th><th>Купівля</th><th>Продаж</th></tr>
        <tr><td>USD Долар</td><td>44.80</td><td>45.15</td></tr>
        <tr><td>EUR Євро</td><td>48.20</td><td>48.70</td></tr>
      </table>
    </body></html>
    """
    src = SourceConfig(
        id="custom_site",
        name="Кантор Тест",
        kind="website",
        url="https://example.com/rates",
        city="Львів",
    )
    upd = parse_generic_website_html(html, src)
    assert upd is not None
    assert upd.rates["USD"].buy == 44.80
    assert upd.rates["EUR"].sell == 48.70
    assert len(upd.offers) == 2
