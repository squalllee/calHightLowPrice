#!/usr/bin/env python3
"""以 yfinance 查詢台股 Yahoo Finance 行情的 Python 桌面程式。"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import warnings
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Dict, Optional
from urllib.request import Request, urlopen

import yfinance as yf


warnings.filterwarnings("ignore", message="Timestamp.utcnow is deprecated")


def as_number(value: Any) -> Optional[float]:
    """將 Yahoo/pandas 的數值轉成可輸出的 Python 數字。"""

    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def as_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def normalize_symbol(value: str) -> str:
    """接受股票代號，但固定只查詢 Yahoo Finance 的 .TW 市場。"""

    code = value.strip().upper()
    for suffix in (".TW", ".TWO"):
        if code.endswith(suffix):
            code = code[: -len(suffix)]
            break

    if not re.fullmatch(r"\d{1,6}", code):
        raise ValueError("股票代號必須是 1 至 6 位數字")
    return f"{code}.TW"


def fast_value(fast_info: Any, key: str) -> Optional[float]:
    try:
        value = fast_info.get(key) if hasattr(fast_info, "get") else fast_info[key]
    except Exception:
        return None
    return as_number(value)


def fast_text(fast_info: Any, key: str) -> Optional[str]:
    try:
        value = fast_info.get(key) if hasattr(fast_info, "get") else fast_info[key]
    except Exception:
        return None
    return as_text(value)


def get_metadata(ticker: yf.Ticker) -> Dict[str, Any]:
    try:
        value = ticker.history_metadata
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


class _OpenGraphTitleParser(HTMLParser):
    """讀取 Yahoo 台灣頁面的 og:title 中文股票名稱。"""

    def __init__(self) -> None:
        super().__init__()
        self.title: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag.lower() != "meta":
            return
        attributes = dict(attrs)
        if attributes.get("property", "").lower() == "og:title":
            self.title = attributes.get("content")


COMMON_CHINESE_NAMES = {
    "2330": "台積電",
    "2317": "鴻海",
    "0050": "元大台灣50",
    "2454": "聯發科",
}


def get_yahoo_chinese_name(symbol: str) -> Optional[str]:
    """從 Yahoo 台灣個股頁面的 og:title 取得中文名稱，不使用代理。"""

    try:
        request = Request(
            f"https://tw.stock.yahoo.com/quote/{symbol}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urlopen(request, timeout=8) as response:
            html = response.read().decode("utf-8", "ignore")
        parser = _OpenGraphTitleParser()
        parser.feed(html)
        if parser.title:
            name = re.split(r"\s*\(", parser.title, maxsplit=1)[0].strip()
            return name or None
    except Exception:
        pass
    return None


def get_company_name(ticker: yf.Ticker, symbol: str) -> str:
    """公司名稱是輔助欄位，Yahoo 暫時無法提供時仍保留行情結果。"""

    code = symbol.split(".", 1)[0]
    if code in COMMON_CHINESE_NAMES:
        return COMMON_CHINESE_NAMES[code]

    chinese_name = get_yahoo_chinese_name(symbol)
    if chinese_name:
        return chinese_name

    try:
        info = ticker.info
        if isinstance(info, dict):
            return as_text(info.get("shortName") or info.get("longName")) or symbol
    except Exception:
        pass
    return symbol


def fetch_quote(symbol: str) -> Dict[str, Any]:
    """直接從 Yahoo Finance 取得指定 .TW 股票的最新可用行情。"""

    ticker = yf.Ticker(symbol)
    history = ticker.history(
        period="5d",
        interval="1d",
        auto_adjust=False,
        actions=False,
        raise_errors=True,
    )
    if history is None or history.empty:
        raise LookupError("Yahoo Finance 查無此股票代號")

    history = history.dropna(subset=["Close"])
    if history.empty:
        raise LookupError("Yahoo Finance 查無有效收盤資料")

    latest = history.iloc[-1]
    previous = history.iloc[-2] if len(history.index) > 1 else None
    metadata = get_metadata(ticker)

    try:
        fast_info = ticker.fast_info
    except Exception:
        fast_info = {}

    previous_close = fast_value(fast_info, "previous_close")
    if previous_close is None and previous is not None:
        previous_close = as_number(previous.get("Close"))
    if previous_close is None:
        previous_close = as_number(metadata.get("chartPreviousClose"))

    current_price = fast_value(fast_info, "last_price") or as_number(latest.get("Close"))
    open_price = fast_value(fast_info, "open") or as_number(latest.get("Open"))
    high_price = fast_value(fast_info, "day_high") or as_number(latest.get("High"))
    low_price = fast_value(fast_info, "day_low") or as_number(latest.get("Low"))
    volume = fast_value(fast_info, "last_volume")
    if volume is None:
        volume = as_number(latest.get("Volume")) or 0

    if previous_close is None or current_price is None:
        raise LookupError("Yahoo Finance 沒有回傳完整行情")

    return {
        "symbol": symbol,
        "shortName": get_company_name(ticker, symbol),
        "prevClose": previous_close,
        "openPrice": open_price,
        "highPrice": high_price,
        "lowPrice": low_price,
        "currentPrice": current_price,
        "volume": volume,
        "currency": fast_text(fast_info, "currency") or as_text(metadata.get("currency")) or "TWD",
        "source": "Yahoo Finance via yfinance",
    }


def tick_size(price: float) -> float:
    if price < 10:
        return 0.01
    if price < 50:
        return 0.05
    if price < 100:
        return 0.1
    if price < 500:
        return 0.5
    if price < 1000:
        return 1
    return 5


def limit_price(previous_close: float, multiplier: float, rounder: Any) -> Dict[str, Any]:
    raw_price = previous_close * multiplier
    tick = tick_size(raw_price)
    price = round(rounder((raw_price + 1e-12) / tick) * tick, 2)
    percentage = (price - previous_close) / previous_close * 100
    return {"price": price, "pct": round(percentage, 2)}


def build_result(quote: Dict[str, Any]) -> Dict[str, Any]:
    previous_close = float(quote["prevClose"])
    return {
        **quote,
        "limitUp": limit_price(previous_close, 1.1, math.floor),
        "limitDown": limit_price(previous_close, 0.9, math.ceil),
    }


def format_price(value: Any) -> str:
    number = as_number(value)
    return "--" if number is None else f"{number:,.2f}"


def format_number(value: Any) -> str:
    number = as_number(value)
    return "--" if number is None else f"{number:,.0f}"


def print_quote(result: Dict[str, Any]) -> None:
    print(f"資料來源：{result['source']}")
    print(f"股票：{result['shortName']} ({result['symbol']})")
    print(f"目前價格：{format_price(result['currentPrice'])} {result['currency']}")
    print(f"昨日收盤：{format_price(result['prevClose'])}")
    print(f"今日開盤：{format_price(result['openPrice'])}")
    print(f"今日最高：{format_price(result['highPrice'])}")
    print(f"今日最低：{format_price(result['lowPrice'])}")
    print(f"成交量：{format_number(result['volume'])} 股")
    print(f"漲停價：{format_price(result['limitUp']['price'])} ({result['limitUp']['pct']:+.2f}%)")
    print(f"跌停價：{format_price(result['limitDown']['price'])} ({result['limitDown']['pct']:+.2f}%)")


def run_gui(initial_code: str) -> int:
    """啟動不需要瀏覽器或後端服務的 PySide6 桌面介面。"""

    try:
        from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
        from PySide6.QtWidgets import (
            QApplication,
            QFrame,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QPushButton,
            QSizePolicy,
            QVBoxLayout,
            QWidget,
        )
    except ImportError:
        print("錯誤：尚未安裝 PySide6，請先執行 pip install -r requirements.txt。", file=sys.stderr)
        return 1

    class QuoteWorker(QObject):
        succeeded = Signal(object)
        failed = Signal(str)
        completed = Signal()

        def __init__(self, symbol: str) -> None:
            super().__init__()
            self.symbol = symbol

        @Slot()
        def run(self) -> None:
            try:
                self.succeeded.emit(build_result(fetch_quote(self.symbol)))
            except Exception as exc:
                self.failed.emit(str(exc))
            finally:
                self.completed.emit()

    app = QApplication(sys.argv)
    app.setApplicationName("台股行情查詢")

    window = QWidget()
    window.setWindowTitle("台股行情查詢")
    window.resize(820, 700)
    window.setMinimumSize(680, 600)
    window.setStyleSheet(
        """
        QWidget { background: #F4F7FB; color: #17233D; font-family: Arial, 'PingFang TC'; }
        QFrame#quoteCard { background: #FFFFFF; border: 1px solid #E0E6F0; border-radius: 14px; }
        QFrame#metricBox { background: #F7F9FC; border-radius: 8px; }
        QFrame#upBox { background: #EAF8F0; border-radius: 8px; }
        QFrame#downBox { background: #FFF0F1; border-radius: 8px; }
        QLineEdit { background: #FFFFFF; border: 1px solid #D9E1EF; border-radius: 8px; padding: 12px; font-size: 15px; }
        QLineEdit:focus { border: 2px solid #1769E0; }
        QPushButton#searchButton { background: #1769E0; color: #FFFFFF; border: none; border-radius: 8px; padding: 12px 24px; font-size: 13px; font-weight: 700; }
        QPushButton#searchButton:hover { background: #0F55BC; }
        QPushButton#searchButton:disabled { background: #91AEDB; }
        QPushButton#quickButton { background: #E8F0FF; color: #1769E0; border: none; border-radius: 6px; padding: 6px 12px; font-weight: 700; }
        QPushButton#quickButton:hover { background: #D6E5FF; }
        """
    )

    root_layout = QVBoxLayout(window)
    root_layout.setContentsMargins(28, 24, 28, 24)
    root_layout.setSpacing(14)

    title = QLabel("台股行情查詢")
    title.setStyleSheet("font-size: 25px; font-weight: 700;")
    # intro = QLabel("直接使用 Python 取得 Yahoo Finance 行情，僅查詢 .TW 市場。")
    # intro.setStyleSheet("color: #6F7B91; font-size: 11px;")
    root_layout.addWidget(title)
    # root_layout.addWidget(intro)

    search_row = QHBoxLayout()
    search_row.setSpacing(10)
    entry = QLineEdit(initial_code)
    entry.setPlaceholderText("輸入股票代號，例如 2330")
    search_button = QPushButton("查詢行情")
    search_button.setObjectName("searchButton")
    search_row.addWidget(entry, 1)
    search_row.addWidget(search_button)
    root_layout.addLayout(search_row)

    quick_row = QHBoxLayout()
    quick_row.setSpacing(6)
    quick_title = QLabel("熱門查詢")
    quick_title.setStyleSheet("color: #6F7B91; font-size: 10px;")
    quick_row.addWidget(quick_title)
    quick_buttons = []
    for code in ("2330", "2317", "0050", "2454"):
        quick_button = QPushButton(code)
        quick_button.setProperty("class", "quickButton")
        quick_button.setObjectName("quickButton")
        quick_buttons.append((code, quick_button))
        quick_row.addWidget(quick_button)
    quick_row.addStretch()
    root_layout.addLayout(quick_row)

    status = QLabel("輸入代號後開始查詢")
    status.setStyleSheet("color: #6F7B91; font-size: 10px;")
    root_layout.addWidget(status)

    quote_card = QFrame()
    quote_card.setObjectName("quoteCard")
    quote_layout = QVBoxLayout(quote_card)
    quote_layout.setContentsMargins(22, 20, 22, 20)
    quote_layout.setSpacing(16)
    root_layout.addWidget(quote_card, 1)

    quote_header = QHBoxLayout()
    identity = QVBoxLayout()
    tag = QLabel("上市 · .TW")
    tag.setStyleSheet("background: #E8F0FF; color: #1769E0; border-radius: 5px; padding: 5px 8px; font-weight: 700;")
    name = QLabel("尚未查詢")
    name.setStyleSheet("font-size: 20px; font-weight: 700; padding-top: 8px;")
    symbol = QLabel("--")
    symbol.setStyleSheet("color: #6F7B91; font-size: 11px;")
    identity.addWidget(tag, 0, Qt.AlignmentFlag.AlignLeft)
    identity.addWidget(name)
    identity.addWidget(symbol)
    quote_header.addLayout(identity)
    quote_header.addStretch()
    current_box = QVBoxLayout()
    current_title = QLabel("目前價格")
    current_title.setStyleSheet("color: #6F7B91; font-size: 10px;")
    current = QLabel("--")
    current.setStyleSheet("color: #1769E0; font-size: 30px; font-weight: 700;")
    current_unit = QLabel("元")
    current_unit.setStyleSheet("color: #6F7B91; font-size: 10px;")
    current_box.addWidget(current_title, 0, Qt.AlignmentFlag.AlignRight)
    current_box.addWidget(current, 0, Qt.AlignmentFlag.AlignRight)
    current_box.addWidget(current_unit, 0, Qt.AlignmentFlag.AlignRight)
    quote_header.addLayout(current_box)
    quote_layout.addLayout(quote_header)

    metrics_layout = QHBoxLayout()
    metrics_layout.setSpacing(8)

    def metric(title_text: str, color: str = "#17233D") -> QLabel:
        box = QFrame()
        box.setObjectName("metricBox")
        box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(12, 10, 12, 10)
        title_label = QLabel(title_text)
        title_label.setStyleSheet("color: #6F7B91; font-size: 9px;")
        value_label = QLabel("--")
        value_label.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: 700;")
        box_layout.addWidget(title_label)
        box_layout.addWidget(value_label)
        metrics_layout.addWidget(box)
        return value_label

    prev_close = metric("昨日收盤")
    opening = metric("今日開盤")
    high = metric("最高", "#16804B")
    low = metric("最低", "#C83C4A")
    volume = metric("成交量")
    quote_layout.addLayout(metrics_layout)

    limit_title = QLabel("PRICE LIMITS  ·  依昨日收盤與台股升降單位計算")
    limit_title.setStyleSheet("color: #6F7B91; font-size: 9px; font-weight: 700;")
    quote_layout.addWidget(limit_title)
    limits_layout = QHBoxLayout()
    limits_layout.setSpacing(8)

    def limit_box(object_name: str, title_text: str, color: str) -> QLabel:
        box = QFrame()
        box.setObjectName(object_name)
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(14, 10, 14, 10)
        title_label = QLabel(title_text)
        title_label.setStyleSheet(f"color: {color}; font-size: 10px; font-weight: 700;")
        value_label = QLabel("--")
        value_label.setStyleSheet(f"color: {color}; font-size: 16px; font-weight: 700;")
        box_layout.addWidget(title_label)
        box_layout.addWidget(value_label)
        limits_layout.addWidget(box)
        return value_label

    limit_up = limit_box("upBox", "漲停價", "#16804B")
    limit_down = limit_box("downBox", "跌停價", "#C83C4A")
    quote_layout.addLayout(limits_layout)

    # footer = QLabel("Python desktop UI · 不儲存個人資料 · 價格資料由 Yahoo Finance 提供")
    # footer.setStyleSheet("color: #6F7B91; font-size: 9px;")
    # root_layout.addWidget(footer)

    state: Dict[str, Any] = {"thread": None, "worker": None}

    def set_status(text: str, color: str = "#6F7B91") -> None:
        status.setText(text)
        status.setStyleSheet(f"color: {color}; font-size: 10px;")

    def apply_result(result: Dict[str, Any]) -> None:
        name.setText(result["shortName"])
        symbol.setText(f"{result['symbol']} · {result['currency']}")
        current.setText(format_price(result["currentPrice"]))
        prev_close.setText(format_price(result["prevClose"]))
        opening.setText(format_price(result["openPrice"]))
        high.setText(format_price(result["highPrice"]))
        low.setText(format_price(result["lowPrice"]))
        volume.setText(f"{format_number(result['volume'])} 股")
        limit_up.setText(f"{format_price(result['limitUp']['price'])} ({result['limitUp']['pct']:+.2f}%)")
        limit_down.setText(f"{format_price(result['limitDown']['price'])} ({result['limitDown']['pct']:+.2f}%)")
        set_status(f"更新於 {datetime.now().strftime('%H:%M:%S')} · 資料來源：Yahoo Finance")

    def finish_worker() -> None:
        search_button.setEnabled(True)
        search_button.setText("查詢行情")

    def search() -> None:
        code = entry.text().strip().upper()
        try:
            symbol_code = normalize_symbol(code)
        except ValueError as exc:
            set_status(str(exc), "#C83C4A")
            return

        search_button.setEnabled(False)
        search_button.setText("查詢中…")
        set_status(f"正在查詢 {symbol_code} …", "#1769E0")

        thread = QThread()
        worker = QuoteWorker(symbol_code)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(apply_result)
        worker.failed.connect(lambda message: set_status(f"查詢失敗：{message}", "#C83C4A"))
        worker.completed.connect(finish_worker)
        worker.completed.connect(thread.quit)
        worker.completed.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: state.update({"thread": None, "worker": None}))
        state["thread"] = thread
        state["worker"] = worker
        thread.start()

    search_button.clicked.connect(search)
    entry.returnPressed.connect(search)
    for code, quick_button in quick_buttons:
        quick_button.clicked.connect(lambda checked=False, value=code: (entry.setText(value), search()))

    window.show()
    QTimer.singleShot(150, search)
    return app.exec()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="使用 yfinance 查詢 Yahoo Finance 台股行情")
    parser.add_argument("code", nargs="?", default="2330", help="台股代號，例如 2330 或 2330.TW")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式輸出")
    parser.add_argument("--cli", action="store_true", help="使用命令列文字輸出，不啟動 UI")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.json and not args.cli:
        return run_gui(args.code)

    try:
        symbol = normalize_symbol(args.code)
        result = build_result(fetch_quote(symbol))
    except (ValueError, LookupError) as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"錯誤：無法取得 Yahoo Finance 行情（{exc}）", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_quote(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
