import argparse
import os
import re
from pathlib import Path

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, url_for
from waitress import serve

from bot import carregar_catalogo, formatar_valor
from gladepay import GladePay
from pagamentos import Cobranca, ErroGateway, imagem_pix
from pedidos import Pedidos
from vendas import Vendas


class PixDeDemonstracao:
    def criar(self, referencia, valor_centavos, descricao):
        return Cobranca(referencia, f"LUME-PIX-DEMONSTRACAO:{referencia}")


def criar_app(*, produtos, banco, gateway, usuario_bot="", simulacao=False, venda_direta=False):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    app.jinja_env.globals.update(simulacao=simulacao, formatar_valor=formatar_valor)

    def vendas():
        if "vendas" not in g:
            g.pedidos = Pedidos(banco)
            g.vendas = Vendas(g.pedidos)
        return g.vendas

    def buscar(chave):
        venda = vendas().obter(chave)
        if venda is None:
            abort(404)
        return venda

    def voltar(chave):
        return redirect(url_for("checkout", chave=chave), code=303)

    @app.teardown_appcontext
    def fechar(_erro):
        pedidos = g.pop("pedidos", None)
        if pedidos is not None:
            pedidos.fechar()

    @app.after_request
    def cabecalhos(resposta):
        if request.endpoint != "static":
            resposta.headers["Cache-Control"] = "no-store"
        resposta.headers["Referrer-Policy"] = "no-referrer"
        resposta.headers["X-Content-Type-Options"] = "nosniff"
        resposta.headers["X-Frame-Options"] = "DENY"
        resposta.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "form-action 'self'; base-uri 'none'"
        )
        return resposta

    @app.get("/")
    def catalogo():
        if venda_direta:
            return redirect(f"https://t.me/{usuario_bot}")
        return render_template("catalogo.html", produtos=produtos.values())

    @app.get("/healthz")
    def saude():
        return jsonify(status="ok")

    @app.post("/comprar/<produto_id>")
    def comprar(produto_id):
        if venda_direta:
            return redirect(f"https://t.me/{usuario_bot}", code=303)
        produto = produtos.get(produto_id)
        if produto is None:
            abort(404)
        return voltar(vendas().abrir(produto))

    @app.get("/checkout/<chave>")
    def checkout(chave):
        venda = buscar(chave)
        link_bot = f"https://t.me/{usuario_bot}?start=pix_{venda['chave_telegram']}"
        return render_template("checkout.html", venda=venda, link_bot=link_bot)

    @app.post("/checkout/<chave>/pix")
    def gerar_pix(chave):
        venda = buscar(chave)
        try:
            vendas().gerar_pix(venda, gateway)
        except ErroGateway as erro:
            app.logger.warning("Não foi possível emitir um Pix da GladePay. %s", erro)
        return voltar(chave)

    @app.get("/checkout/<chave>/status")
    def estado(chave):
        venda = buscar(chave)
        return jsonify(estado=venda["estado"], conectado=venda["comprador"] is not None)

    @app.get("/checkout/<chave>/qr.png")
    def qr_pix(chave):
        venda = buscar(chave)
        if venda["estado"] != "pendente" or not venda["pix"]:
            abort(404)
        return send_file(imagem_pix(venda["pix"]), mimetype="image/png", max_age=0)

    if simulacao:
        @app.post("/checkout/<chave>/conectar-teste")
        def conectar_teste(chave):
            venda = buscar(chave)
            vendas().vincular(venda["chave_telegram"], 1)
            return voltar(chave)

        @app.post("/checkout/<chave>/pagar-teste")
        def pagar_teste(chave):
            vendas().simular_pagamento(buscar(chave))
            return voltar(chave)

    @app.errorhandler(404)
    def pagina_indisponivel(_erro):
        return render_template("indisponivel.html"), 404

    return app


def main():
    argumentos = argparse.ArgumentParser(description="Checkout Pix para a loja de ebooks.")
    argumentos.add_argument("--simulacao", action="store_true")
    argumentos.add_argument("--host", default="127.0.0.1")
    argumentos.add_argument("--port", type=int, default=3000)
    opcoes = argumentos.parse_args()
    catalogo = os.environ.get("BOT_CATALOGO")
    usuario_bot = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().removeprefix("@")
    if opcoes.simulacao:
        banco = Path("dados/checkout-simulacao.sqlite3")
        catalogo = catalogo or "catalogo.exemplo.json"
        gateway = PixDeDemonstracao()
    else:
        banco = Path(os.environ.get("BOT_BANCO", "dados/vendas.sqlite3"))
        if not catalogo:
            argumentos.error("Informe BOT_CATALOGO com o catálogo da loja.")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", usuario_bot):
            argumentos.error("Configure TELEGRAM_BOT_USERNAME com o nome do bot.")
        try:
            gateway = GladePay(os.environ.get("GLADEPAY_API_KEY", "").strip())
        except ValueError as erro:
            argumentos.error(str(erro))
    app = criar_app(
        produtos=carregar_catalogo(Path(catalogo)),
        banco=banco,
        gateway=gateway,
        usuario_bot=usuario_bot,
        simulacao=opcoes.simulacao,
    )
    serve(app, host=opcoes.host, port=opcoes.port)


if __name__ == "__main__":
    main()
