import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from threading import Event, Thread

from flask import Flask, jsonify, render_template
from waitress import serve

from bot import catalogo_do_ambiente
from gladepay import GladePay
from pedidos import Pedidos
from telegram_api import ErroTelegram, Telegram
from web import criar_app


def pagina_de_configuracao():
    app = Flask(__name__)
    app.jinja_env.globals["simulacao"] = False

    @app.get("/")
    def catalogo():
        return render_template("configuracao.html"), 503, {"Cache-Control": "no-store"}

    @app.get("/healthz")
    def saude():
        return jsonify(status="aguardando configuração")

    return app


def configurar():
    chave = os.environ.get("GLADEPAY_API_KEY", "").strip()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    catalogo_json = os.environ.get("BOT_CATALOGO_JSON", "").strip()
    catalogo = os.environ.get("BOT_CATALOGO", "").strip()
    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Configure a variável TELEGRAM_BOT_TOKEN.")
    gateway = GladePay(chave)
    if not catalogo_json and not catalogo:
        raise ValueError("Configure o catálogo em BOT_CATALOGO_JSON.")
    if os.environ.get("RAILWAY_ENVIRONMENT_ID") and not volume:
        raise ValueError("Anexe o volume persistente do Railway antes de ativar a loja.")

    try:
        produtos = catalogo_do_ambiente()
    except (OSError, TypeError, ValueError):
        raise ValueError("Corrija o catálogo da loja.") from None

    telegram = Telegram(token)
    bot = telegram.chamar("getMe")
    for grupo in {produto.grupo for produto in produtos.values()}:
        membro = telegram.chamar("getChatMember", chat_id=grupo, user_id=bot["id"])
        if membro["status"] != "administrator" or not membro.get("can_invite_users"):
            raise ValueError(f"Dê ao bot permissão de administrador para convidar no grupo {grupo}.")
        chat = telegram.chamar("getChat", chat_id=grupo)
        if (
            chat["type"] not in {"group", "supergroup", "channel"}
            or chat.get("username")
            or chat.get("active_usernames")
        ):
            raise ValueError(f"Configure {grupo} como um grupo ou canal privado do Telegram.")

    diretorio = Path(volume or "dados")
    banco = Path(os.environ.setdefault("BOT_BANCO", str(diretorio / "vendas.sqlite3")))
    Pedidos(banco).fechar()
    return criar_app(
        produtos=produtos, banco=banco, gateway=gateway, usuario_bot=bot["username"],
        venda_direta=True,
    )


def servir_com_bot(app, porta):
    encerrando = Event()
    bot = subprocess.Popen([sys.executable, "bot.py"])

    def vigiar_bot():
        status = bot.wait()
        if not encerrando.is_set():
            logging.error("O bot encerrou com código %d. O serviço inteiro será reiniciado.", status)
            os._exit(1)

    Thread(target=vigiar_bot, daemon=True).start()
    try:
        serve(app, host="0.0.0.0", port=porta)
    finally:
        encerrando.set()
        if bot.poll() is None:
            bot.terminate()
            try:
                bot.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bot.kill()
                bot.wait()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    porta = int(os.environ.get("PORT", "3000"))
    try:
        app = configurar()
    except ValueError as erro:
        logging.info("Loja aguardando configuração. %s", erro)
        serve(pagina_de_configuracao(), host="0.0.0.0", port=porta)
    except ErroTelegram as erro:
        if erro.codigo in {400, 401, 403, 404}:
            logging.warning("Verifique o token do bot e as permissões dos grupos. %s", erro)
            serve(pagina_de_configuracao(), host="0.0.0.0", port=porta)
        else:
            raise
    else:
        servir_com_bot(app, porta)


if __name__ == "__main__":
    main()
