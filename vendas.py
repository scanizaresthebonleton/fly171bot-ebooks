import logging
import time
from secrets import token_urlsafe
from uuid import uuid4

from pagamentos import ErroGateway


class Vendas:
    def __init__(self, pedidos):
        self.db = pedidos.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS vendas (
                    id TEXT PRIMARY KEY,
                    chave_web TEXT NOT NULL UNIQUE,
                    chave_telegram TEXT NOT NULL UNIQUE,
                    produto TEXT NOT NULL,
                    titulo TEXT NOT NULL,
                    valor INTEGER NOT NULL,
                    grupo INTEGER NOT NULL,
                    estado TEXT NOT NULL DEFAULT 'novo',
                    comprador INTEGER,
                    cobranca TEXT UNIQUE,
                    pix TEXT,
                    consultado REAL NOT NULL DEFAULT 0,
                    pedido TEXT
                )
            """)

    def abrir(self, produto):
        chave = token_urlsafe(32)
        with self.db:
            self.db.execute(
                """
                INSERT INTO vendas (id, chave_web, chave_telegram, produto, titulo, valor, grupo)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (uuid4().hex, chave, token_urlsafe(32), produto.id, produto.titulo,
                 produto.valor, produto.grupo),
            )
        return chave

    def obter(self, chave):
        return self.db.execute("SELECT * FROM vendas WHERE chave_web = ?", (chave,)).fetchone()

    def vincular(self, chave, comprador):
        with self.db:
            self.db.execute(
                """
                UPDATE vendas SET comprador = ? WHERE chave_telegram = ? AND comprador IS NULL
                """,
                (comprador, chave),
            )
            return self.db.execute(
                "SELECT * FROM vendas WHERE chave_telegram = ? AND comprador = ?",
                (chave, comprador),
            ).fetchone()

    def gerar_pix(self, venda, gateway):
        agora = time.time()
        with self.db:
            reservado = self.db.execute(
                """
                UPDATE vendas SET estado = 'criando', consultado = ?
                WHERE id = ? AND (estado = 'novo' OR (estado = 'criando' AND consultado <= ?))
                """,
                (agora, venda["id"], agora - 10),
            ).rowcount
        if not reservado:
            return
        cobranca = gateway.criar(venda["id"], venda["valor"], venda["titulo"])
        if not cobranca.id or not cobranca.copia_e_cola:
            raise ErroGateway("Cobrança indisponível.")
        with self.db:
            self.db.execute(
                """
                UPDATE vendas SET estado = 'pendente', cobranca = ?, pix = ?, consultado = 0
                WHERE id = ? AND estado = 'criando'
                """,
                (cobranca.id, cobranca.copia_e_cola, venda["id"]),
            )

    def simular_pagamento(self, venda):
        with self.db:
            self.db.execute(
                """
                UPDATE vendas SET estado = 'pago' WHERE id = ? AND estado = 'pendente'
                AND comprador IS NOT NULL
                """,
                (venda["id"],),
            )

    def revisar(self, gateway):
        agora = time.time()
        vendas = self.db.execute(
            """
            SELECT id, cobranca, valor FROM vendas
            WHERE estado = 'pendente' AND consultado <= ? ORDER BY consultado LIMIT 5
            """,
            (agora - 10,),
        ).fetchall()
        for venda in vendas:
            try:
                self._conferir(venda, gateway)
            except ErroGateway as erro:
                logging.warning("Falha ao consultar cobrança GladePay. %s", erro)

    def _conferir(self, venda, gateway):
        with self.db:
            self.db.execute(
                "UPDATE vendas SET consultado = ? WHERE id = ?", (time.time(), venda["id"])
            )
        confirmacao = gateway.consultar(venda["cobranca"])
        if (
            confirmacao.id != venda["cobranca"]
            or confirmacao.referencia != venda["id"]
            or confirmacao.moeda != "BRL"
            or confirmacao.valor_centavos != venda["valor"]
        ):
            raise ErroGateway("A transação não corresponde ao pedido.")
        if confirmacao.status in {"pago", "expirado", "cancelado"}:
            with self.db:
                self.db.execute(
                    "UPDATE vendas SET estado = ? WHERE id = ? AND estado = 'pendente'",
                    (confirmacao.status, venda["id"]),
                )

    def para_entregar(self):
        return self.db.execute(
            """
            SELECT * FROM vendas WHERE estado = 'pago' AND comprador IS NOT NULL
            AND pedido IS NULL ORDER BY rowid LIMIT 10
            """
        ).fetchall()

    def preparar_entrega(self, venda):
        if venda["estado"] != "pago" or venda["comprador"] is None:
            return None
        with self.db:
            self.db.execute(
                """
                UPDATE pedidos SET estado = 'substituido'
                WHERE comprador = ? AND produto = ? AND estado IN ('criando', 'pendente')
                """,
                (venda["comprador"], venda["produto"]),
            )
            self.db.execute(
                """
                INSERT INTO pedidos (id, comprador, produto, titulo, valor, grupo, estado, cobranca)
                VALUES (?, ?, ?, ?, ?, ?, 'pago', ?)
                ON CONFLICT DO NOTHING
                """,
                (venda["id"], venda["comprador"], venda["produto"], venda["titulo"],
                 venda["valor"], venda["grupo"], venda["cobranca"]),
            )
            pedido = self.db.execute(
                "SELECT * FROM pedidos WHERE comprador = ? AND produto = ? AND estado = 'pago'",
                (venda["comprador"], venda["produto"]),
            ).fetchone()
            if pedido is not None:
                self.db.execute("UPDATE vendas SET pedido = ? WHERE id = ?", (pedido["id"], venda["id"]))
        return pedido
