"""Backtest results (spec §7). The run itself is a CLI job (`backtest.py run`,
a few minutes of Yahoo fetches plus the grid); the app only reads its output."""
from flask import Blueprint, jsonify

import backtest

bp = Blueprint("backtest", __name__)


@bp.route("/results", methods=["GET"])
def results():
    out = backtest.load_results()
    if out is None:
        return jsonify({"success": False,
                        "error": "No backtest yet. Run `venv/bin/python backtest.py run`."}), 404
    return jsonify({"success": True, "data": out})
