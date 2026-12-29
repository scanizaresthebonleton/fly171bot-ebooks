import sqlite3
import time
from pathlib import Path
from uuid import uuid4


class Pedidos:
    def __init__(self, caminho: Path):
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(caminho)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS pedidos (
                    id TEXT PRIMARY KEY,
                    comprador INTEGER NOT NULL,
                    produto TEXT NOT NULL,
                    titulo TEXT NOT NULL,
                    valor INTEGER NOT NULL,
                    grupo INTEGER NOT NULL,
                    arquivo TEXT,
                    ficha TEXT,
                    aviso TEXT,
                    estado TEXT NOT NULL DEFAULT 'criando',
                    cobranca TEXT UNIQUE,
                    pix TEXT,
                    pix_expira TEXT,
                    convite TEXT UNIQUE,
                    enviado INTEGER NOT NULL DEFAULT 0,
                    ingressou INTEGER NOT NULL DEFAULT 0,
                    consultado REAL NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX IF NOT EXISTS pedido_ativo
                ON pedidos (comprador, produto)
                WHERE estado IN ('criando', 'pendente', 'pago');
            """)
        colunas_opcionais = {"arquivo", "ficha", "aviso", "pix_expira"}
        if colunas_opcionais - self._colunas():
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                for coluna in colunas_opcionais - self._colunas():
                    self.db.execute(f"ALTER TABLE pedidos ADD COLUMN {coluna} TEXT")

    def _colunas(self):
        return {coluna["name"] for coluna in self.db.execute("PRAGMA table_info(pedidos)")}

    def fechar(self):
        self.db.close()

    def abrir(self, comprador, produto):
        with self.db:
            self._inserir(comprador, produto.id, produto.titulo, produto.valor, produto.grupo)
            return self.ativo(comprador, produto.id)

    def _inserir(self, comprador, produto, titulo, valor, grupo, arquivo=None, ficha=None, *, aviso=None):
        self.db.execute(
            """
            INSERT INTO pedidos (id, comprador, produto, titulo, valor, grupo, arquivo, ficha, aviso)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (comprador, produto)
                WHERE estado IN ('criando', 'pendente', 'pago') DO NOTHING
            """,
            (uuid4().hex, comprador, produto, titulo, valor, grupo, arquivo, ficha, aviso),
        )

    def ativo(self, comprador, produto):
        return self.db.execute(
            """
            SELECT * FROM pedidos WHERE comprador = ? AND produto = ?
            AND estado IN ('criando', 'pendente', 'pago')
            """,
            (comprador, produto),
        ).fetchone()

    def substituir_pix(self, comprador, pedido_id):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            anterior = self.obter(pedido_id)
            if anterior is None or anterior["comprador"] != comprador:
                return None
            if anterior["estado"] == "pendente":
                self.db.execute(
                    "UPDATE pedidos SET estado = 'substituido' WHERE id = ?", (pedido_id,)
                )
                self._inserir(
                    comprador, anterior["produto"], anterior["titulo"],
                    anterior["valor"], anterior["grupo"],
                )
            return self.ativo(comprador, anterior["produto"])

    def confirmar_pagamento(self, pedido):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ativo = self.ativo(pedido["comprador"], pedido["produto"])
            estado = "pago"
            if ativo is not None and ativo["id"] != pedido["id"]:
                if ativo["estado"] == "pago":
                    estado = "pago_duplicado"
                else:
                    self.db.execute(
                        "UPDATE pedidos SET estado = 'substituido' WHERE id = ?", (ativo["id"],)
                    )
            self.db.execute(
                "UPDATE pedidos SET estado = ? WHERE id = ?", (estado, pedido["id"])
            )
            return self.obter(pedido["id"])

    def obter(self, pedido_id):
        return self.db.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()

    def listar(self, comprador):
        return self.db.execute(
            """
            SELECT * FROM pedidos WHERE comprador = ? AND estado IN ('criando', 'pendente', 'pago')
            ORDER BY rowid DESC
            """,
            (comprador,),
        ).fetchall()

    def criacoes_em_aberto(self):
        return self.db.execute(
            """
            SELECT id, valor, estado FROM pedidos
            WHERE estado IN ('criando', 'substituido') AND cobranca IS NULL
            ORDER BY rowid DESC LIMIT 20
            """
        ).fetchall()

    def atualizar(self, pedido_id, **campos):
        # Os nomes das colunas são definidos pelas chamadas internas do bot.
        atribuicoes = ", ".join(f"{campo} = ?" for campo in campos)
        with self.db:
            self.db.execute(
                f"UPDATE pedidos SET {atribuicoes} WHERE id = ?", (*campos.values(), pedido_id)
            )
        return self.obter(pedido_id)

    def para_revisar(self):
        agora = time.time()
        return self.db.execute(
            """
            SELECT * FROM pedidos
            WHERE (consultado <= ? AND (estado = 'pendente' OR (estado = 'pago' AND enviado = 0)))
               OR (consultado <= ? AND estado = 'substituido' AND cobranca IS NOT NULL)
            ORDER BY consultado LIMIT 10
            """,
            (agora - 30, agora - 120),
        ).fetchall()

    def pelo_convite(self, convite):
        return self.db.execute(
            "SELECT * FROM pedidos WHERE convite = ?", (convite,)
        ).fetchone()
