import os
from flask import Flask, render_template, send_from_directory
from config import PORT
from db import init_db
from routes.market_check import bp as market_check_bp
from routes.research import bp as research_bp
from routes.valuation import bp as valuation_bp
from routes.trades import bp as trades_bp
from routes.trade_import import bp as trade_import_bp
from routes.smart_money import bp as smart_money_bp
from routes.settings import bp as settings_bp
from routes.backup import bp as backup_bp
from routes.system import bp as system_bp
from routes.company import bp as company_bp
from routes.prefill import bp as prefill_bp
from routes.alerts import bp as alerts_bp
from routes.market_data import bp as market_data_bp
from routes.backtest import bp as backtest_bp
from routes.research_import import bp as research_import_bp


def create_app():
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.register_blueprint(market_check_bp, url_prefix="/api/market-check")
    app.register_blueprint(research_bp, url_prefix="/api/research")
    app.register_blueprint(valuation_bp, url_prefix="/api/valuation")
    app.register_blueprint(trades_bp, url_prefix="/api/trades")
    app.register_blueprint(trade_import_bp, url_prefix="/api/trades/import")
    app.register_blueprint(smart_money_bp, url_prefix="/api/smart-money")
    app.register_blueprint(settings_bp, url_prefix="/api/settings")
    app.register_blueprint(backup_bp, url_prefix="/api/backup")
    app.register_blueprint(system_bp, url_prefix="/api/system")
    app.register_blueprint(company_bp, url_prefix="/api/company")
    app.register_blueprint(prefill_bp, url_prefix="/api/prefill")
    app.register_blueprint(alerts_bp, url_prefix="/api/alerts")
    app.register_blueprint(market_data_bp, url_prefix="/api/market-data")
    app.register_blueprint(backtest_bp, url_prefix="/api/backtest")
    app.register_blueprint(research_import_bp, url_prefix="/api/research-import")

    # Home Screen web app manifest. Served from the root (not /static) so its
    # scope covers the whole app, with the registered media type.
    @app.route("/manifest.webmanifest")
    def manifest():
        resp = send_from_directory(app.static_folder, "manifest.webmanifest")
        resp.mimetype = "application/manifest+json"
        return resp

    @app.route("/")
    @app.route("/<path:path>")
    def index(path=""):
        return render_template("index.html")

    return app


if __name__ == "__main__":
    init_db()
    app = create_app()
    debug = os.getenv("FLASK_DEBUG", "1") == "1"
    # Start the background schedulers once. Under the dev reloader Flask spawns two
    # processes; only the reloaded child (WERKZEUG_RUN_MAIN=true) should run the
    # threads. In Docker (FLASK_DEBUG=0, no reloader) this guard is a no-op.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        import alert_job
        import sm_job
        import market_data_job
        alert_job.start_scheduler()
        sm_job.start_scheduler()            # weekly 13F refresh
        market_data_job.start_scheduler()   # daily market-check auto-fill
        import prefill_job
        prefill_job.start_scheduler()       # weekly research Prefill (spec §8)
        import update_job
        update_job.start_scheduler()        # nightly pull + restart
    app.run(host="0.0.0.0", port=PORT, debug=debug, use_reloader=debug)
