import json
import time
from uuid import uuid4

from fichas import aplicar_rotulos, ler_aviso, ler_rotulo, serializar_ficha


class Carteira:
    def __init__(self, pedidos):
        self.pedidos = pedidos
        self.db = pedidos.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS contas (
                id INTEGER PRIMARY KEY,
                saldo INTEGER NOT NULL DEFAULT 0 CHECK (saldo >= 0),
                criada_em TEXT NOT NULL DEFAULT (date('now'))
            );
            CREATE TABLE IF NOT EXISTS catalogo_bot (
                id TEXT PRIMARY KEY,
                titulo TEXT NOT NULL,
                descricao TEXT NOT NULL DEFAULT '',
                valor INTEGER NOT NULL CHECK (valor > 0),
                grupo INTEGER NOT NULL DEFAULT 0,
                arquivo TEXT,
                ficha TEXT,
                categoria_id INTEGER,
                ativo INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS categorias_catalogo (
                id INTEGER PRIMARY KEY,
                nome TEXT NOT NULL COLLATE NOCASE UNIQUE,
                preco INTEGER NOT NULL CHECK (preco > 0)
            );
            CREATE TABLE IF NOT EXISTS rotulos_ficha (
                campo TEXT PRIMARY KEY,
                rotulo TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS configuracoes_loja (
                chave TEXT PRIMARY KEY,
                valor TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recargas (
                id TEXT PRIMARY KEY,
                comprador INTEGER NOT NULL,
                valor INTEGER NOT NULL CHECK (valor > 0),
                estado TEXT NOT NULL DEFAULT 'criando',
                cobranca TEXT UNIQUE,
                pix TEXT,
                pix_expira TEXT,
                consultado REAL NOT NULL DEFAULT 0,
                avisado INTEGER NOT NULL DEFAULT 0,
                substituida_por TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS recarga_ativa ON recargas (comprador, valor)
            WHERE estado IN ('criando', 'pendente');
            CREATE TABLE IF NOT EXISTS gifts (
                codigo TEXT PRIMARY KEY,
                valor INTEGER NOT NULL CHECK (valor > 0 AND valor % 100 = 0),
                limite_pessoas INTEGER NOT NULL CHECK (limite_pessoas > 0),
                limite_por_pessoa INTEGER NOT NULL CHECK (limite_por_pessoa > 0),
                desativado INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS resgates_gift (
                comprador INTEGER NOT NULL,
                mensagem INTEGER NOT NULL,
                codigo TEXT NOT NULL REFERENCES gifts (codigo),
                PRIMARY KEY (comprador, mensagem)
            );
            CREATE INDEX IF NOT EXISTS resgates_por_gift ON resgates_gift (codigo, comprador);
        """)
        migracoes = (
            ("catalogo_bot", "ficha", "TEXT"),
            ("catalogo_bot", "categoria_id", "INTEGER"),
            ("gifts", "desativado", "INTEGER NOT NULL DEFAULT 0"),
        )
        for tabela, coluna, definicao in migracoes:
            if not self._tem_coluna(tabela, coluna):
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    if not self._tem_coluna(tabela, coluna):
                        self.db.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}")

    def _tem_coluna(self, tabela, coluna):
        return any(c["name"] == coluna for c in self.db.execute(f"PRAGMA table_info({tabela})"))

    def conta(self, comprador):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO contas (id) VALUES (?)", (comprador,))
        return self.db.execute("SELECT * FROM contas WHERE id = ?", (comprador,)).fetchone()

    def criar_gift(self, codigo, valor, pessoas, usos):
        with self.db:
            self.db.execute(
                """
                INSERT INTO gifts (codigo, valor, limite_pessoas, limite_por_pessoa)
                VALUES (?, ?, ?, ?)
                """,
                (codigo, valor, pessoas, usos),
            )

    def gift(self, codigo):
        return self.db.execute("SELECT * FROM gifts WHERE codigo = ?", (codigo,)).fetchone()

    def desativar_gift(self, codigo):
        with self.db:
            return self.db.execute(
                "UPDATE gifts SET desativado = 1 WHERE codigo = ? AND desativado = 0", (codigo,)
            ).rowcount == 1

    def gifts_recentes(self):
        return self.db.execute(
            """
            SELECT gift.*,
                (SELECT COUNT(DISTINCT comprador) FROM resgates_gift WHERE codigo = gift.codigo)
                AS pessoas_usaram,
                (SELECT COUNT(*) FROM resgates_gift WHERE codigo = gift.codigo)
                AS total_resgates
            FROM gifts AS gift ORDER BY gift.rowid DESC LIMIT 8
            """
        ).fetchall()

    def resgatar_gift(self, comprador, codigo, mensagem):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            anterior = self.db.execute(
                """
                SELECT g.valor, c.saldo FROM resgates_gift AS r
                JOIN gifts AS g ON g.codigo = r.codigo
                JOIN contas AS c ON c.id = r.comprador
                WHERE r.comprador = ? AND r.mensagem = ?
                """,
                (comprador, mensagem),
            ).fetchone()
            if anterior is not None:
                return "processado", anterior["valor"], anterior["saldo"]

            gift = self.gift(codigo)
            if gift is None:
                return "invalido", None, None
            if gift["desativado"]:
                return "desativado", None, None
            resgates = self.db.execute(
                """
                SELECT COUNT(*) AS total, COUNT(DISTINCT comprador) AS pessoas,
                    COALESCE(SUM(comprador = ?), 0) AS pessoal
                FROM resgates_gift WHERE codigo = ?
                """,
                (comprador, codigo),
            ).fetchone()
            if resgates["total"] >= gift["limite_pessoas"] * gift["limite_por_pessoa"]:
                return "esgotado", None, None
            if resgates["pessoal"] >= gift["limite_por_pessoa"]:
                return "limite_pessoal", None, None
            if not resgates["pessoal"] and resgates["pessoas"] >= gift["limite_pessoas"]:
                return "sem_vagas", None, None

            self.db.execute("INSERT OR IGNORE INTO contas (id) VALUES (?)", (comprador,))
            creditado = self.db.execute(
                """
                UPDATE contas SET saldo = saldo + ?
                WHERE id = ? AND saldo <= 9223372036854775807 - ?
                """,
                (gift["valor"], comprador, gift["valor"]),
            ).rowcount
            if not creditado:
                return "saldo_cheio", None, None
            self.db.execute(
                "INSERT INTO resgates_gift (comprador, mensagem, codigo) VALUES (?, ?, ?)",
                (comprador, mensagem, codigo),
            )
            saldo = self.db.execute("SELECT saldo FROM contas WHERE id = ?", (comprador,)).fetchone()
            return "creditado", gift["valor"], saldo["saldo"]

    def iniciar_catalogo(self, produtos):
        with self.db:
            self.db.executemany(
                """
                INSERT INTO catalogo_bot (id, titulo, descricao, valor, grupo)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET valor = excluded.valor
                """,
                [(p.id, p.titulo, p.descricao, p.valor, p.grupo) for p in produtos.values()],
            )

    def cadastrar(self, titulo, valor, arquivo):
        if valor <= 0 or valor % 100:
            raise ValueError("O ebook deve ter um preço em reais inteiros.")
        with self.db:
            self.db.execute(
                "INSERT INTO catalogo_bot (id, titulo, valor, arquivo) VALUES (?, ?, ?, ?)",
                (uuid4().hex, titulo, valor, arquivo),
            )

    def salvar_ficha(self, ficha, valor, identificador=None):
        if valor <= 0 or valor % 100:
            raise ValueError("O ebook deve ter um preço em reais inteiros.")
        conteudo = serializar_ficha(ficha)
        titulo = ficha["titulo"]["valor"]
        with self.db:
            if identificador is None:
                self.db.execute(
                    "INSERT INTO catalogo_bot (id, titulo, valor, ficha) VALUES (?, ?, ?, ?)",
                    (uuid4().hex, titulo, valor, conteudo),
                )
            else:
                self.db.execute(
                    """UPDATE catalogo_bot SET titulo = ?, valor = CASE WHEN categoria_id IS NULL THEN ? ELSE valor END,
                       ficha = ? WHERE id = ? AND ficha IS NOT NULL""",
                    (titulo, valor, conteudo, identificador),
                )

    def rotulos_ficha(self):
        return dict(self.db.execute("SELECT campo, rotulo FROM rotulos_ficha").fetchall())

    def categorias_catalogo(self):
        return self.db.execute("SELECT * FROM categorias_catalogo ORDER BY nome").fetchall()

    def categoria_catalogo(self, identificador):
        return self.db.execute("SELECT * FROM categorias_catalogo WHERE id = ?", (identificador,)).fetchone()

    def tem_ebooks_sem_categoria(self):
        return self.db.execute(
            """SELECT 1 FROM catalogo_bot WHERE ativo = 1 AND grupo = 0 AND categoria_id IS NULL
               AND (arquivo IS NOT NULL OR ficha IS NOT NULL) LIMIT 1"""
        ).fetchone() is not None

    def sortear_ebook(self, comprador, categoria):
        return self.db.execute(
            """
            SELECT item.id
            FROM catalogo_bot AS item
            WHERE item.ativo = 1 AND item.grupo = 0 AND item.categoria_id IS ?
                AND (item.arquivo IS NOT NULL OR item.ficha IS NOT NULL)
                AND NOT EXISTS (
                    SELECT 1 FROM pedidos
                    WHERE comprador = ? AND produto = item.id AND estado = 'pago'
                )
            ORDER BY RANDOM() LIMIT 1
            """,
            (categoria, comprador),
        ).fetchone()

    def salvar_categoria_catalogo(self, nome, preco, identificador=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existente = self.db.execute("SELECT id FROM categorias_catalogo WHERE nome = ?", (nome,)).fetchone()
            if existente and existente["id"] != identificador:
                raise ValueError("Esse nome de categoria já existe.")
            if identificador is None:
                self.db.execute("INSERT INTO categorias_catalogo (nome, preco) VALUES (?, ?)", (nome, preco))
            else:
                self.db.execute("UPDATE categorias_catalogo SET nome = ?, preco = ? WHERE id = ?", (nome, preco, identificador))
                self.db.execute("UPDATE catalogo_bot SET valor = ? WHERE categoria_id = ?", (preco, identificador))

    def categorizar_ebook(self, ebook, categoria):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            grupo = self.categoria_catalogo(categoria)
            if grupo:
                self.db.execute(
                    "UPDATE catalogo_bot SET categoria_id = ?, valor = ? WHERE id = ? AND grupo = 0",
                    (categoria, grupo["preco"], ebook),
                )

    def importar_fichas(self, lote, categoria=None):
        registros = []
        for ficha, valor in lote:
            if valor is None or valor <= 0 or valor % 100:
                raise ValueError("Cada ebook precisa ter um preço em reais inteiros.")
            registros.append((uuid4().hex, ficha["titulo"]["valor"], valor, serializar_ficha(ficha), categoria))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if categoria is not None:
                grupo = self.categoria_catalogo(categoria)
                if not grupo or any(valor != grupo["preco"] for _, valor in lote):
                    raise ValueError("O preço da categoria mudou. Envie o TXT novamente para conferir.")
            self.db.executemany(
                "INSERT INTO catalogo_bot (id, titulo, valor, ficha, categoria_id) VALUES (?, ?, ?, ?, ?)",
                registros,
            )

    def aviso_padrao(self):
        aviso = self.db.execute("SELECT valor FROM configuracoes_loja WHERE chave = 'aviso_ebook'").fetchone()
        return aviso["valor"] if aviso else None

    def definir_aviso_padrao(self, texto):
        with self.db:
            if texto == "-":
                self.db.execute("DELETE FROM configuracoes_loja WHERE chave = 'aviso_ebook'")
            else:
                # O aviso também precisa caber na legenda de um PDF ou EPUB.
                aviso = ler_aviso(texto, limite=350)
                self.db.execute(
                    """
                    INSERT INTO configuracoes_loja (chave, valor) VALUES ('aviso_ebook', ?)
                    ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor
                    """,
                    (aviso,),
                )

    def definir_rotulo_ficha(self, campo, texto):
        with self.db:
            if texto == "-":
                self.db.execute("DELETE FROM rotulos_ficha WHERE campo = ?", (campo,))
            else:
                rotulo = ler_rotulo(campo, texto, validar=False)
                self.db.execute(
                    """
                    INSERT INTO rotulos_ficha (campo, rotulo) VALUES (?, ?)
                    ON CONFLICT (campo) DO UPDATE SET rotulo = excluded.rotulo
                    """,
                    (campo, rotulo),
                )

    def produtos(self, incluir_ocultos=False):
        return self.db.execute(
            "SELECT * FROM catalogo_bot WHERE ativo = 1 OR ? ORDER BY rowid DESC",
            (incluir_ocultos,),
        ).fetchall()

    def produto(self, identificador, incluir_oculto=False):
        return self.db.execute(
            "SELECT * FROM catalogo_bot WHERE id = ? AND (ativo = 1 OR ?)",
            (identificador, incluir_oculto),
        ).fetchone()

    def alterar_visibilidade(self, identificador, visivel):
        with self.db:
            self.db.execute("UPDATE catalogo_bot SET ativo = ? WHERE id = ?", (visivel, identificador))

    def retirar_estoque(self, identificadores):
        with self.db:
            return self.db.executemany(
                "UPDATE catalogo_bot SET ativo = 0 WHERE id = ? AND grupo = 0 AND ativo = 1",
                ((identificador,) for identificador in identificadores),
            ).rowcount

    def comprar(self, comprador, identificador, valor_esperado):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            produto = self.produto(identificador)
            if produto is None or produto["valor"] != valor_esperado:
                return "indisponivel", None
            ativo = self.pedidos.ativo(comprador, identificador)
            if ativo is not None and ativo["estado"] == "pago":
                return "ja_comprado", ativo
            debitado = self.db.execute(
                "UPDATE contas SET saldo = saldo - ? WHERE id = ? AND saldo >= ?",
                (produto["valor"], comprador, produto["valor"]),
            ).rowcount
            if not debitado:
                return "sem_saldo", None
            if ativo is not None:
                self.db.execute(
                    "UPDATE pedidos SET estado = 'substituido' WHERE id = ?", (ativo["id"],)
                )
            ficha = produto["ficha"]
            if ficha:
                rotulos = self.rotulos_ficha()
                if rotulos:
                    ficha = json.dumps(aplicar_rotulos(json.loads(ficha), rotulos), ensure_ascii=False)
            self.pedidos._inserir(
                comprador, identificador, produto["titulo"], produto["valor"], produto["grupo"],
                produto["arquivo"], ficha, aviso=self.aviso_padrao() if ficha or produto["arquivo"] else None,
            )
            pedido = self.pedidos.ativo(comprador, identificador)
            self.db.execute("UPDATE pedidos SET estado = 'pago' WHERE id = ?", (pedido["id"],))
            return "comprado", self.pedidos.obter(pedido["id"])

    def recarga(self, identificador):
        return self.db.execute("SELECT * FROM recargas WHERE id = ?", (identificador,)).fetchone()

    def abrir_recarga(self, comprador, valor, substituir=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if substituir is not None:
                anterior = self.recarga(substituir)
                if anterior is None or anterior["comprador"] != comprador or anterior["valor"] != valor:
                    return None
                if anterior["substituida_por"]:
                    return self.recarga(anterior["substituida_por"])
                if anterior["estado"] != "pendente":
                    return anterior
                self.db.execute(
                    "UPDATE recargas SET estado = 'substituido' WHERE id = ?", (substituir,),
                )
            ativa = self.db.execute(
                """
                SELECT * FROM recargas WHERE comprador = ? AND valor = ?
                AND estado IN ('criando', 'pendente')
                """,
                (comprador, valor),
            ).fetchone()
            if ativa is not None:
                return ativa
            identificador = uuid4().hex
            self.db.execute(
                "INSERT INTO recargas (id, comprador, valor) VALUES (?, ?, ?)",
                (identificador, comprador, valor),
            )
            if substituir is not None:
                self.db.execute(
                    "UPDATE recargas SET substituida_por = ? WHERE id = ?", (identificador, substituir),
                )
            return self.recarga(identificador)

    def recargas_do_cliente(self, comprador):
        return self.db.execute(
            """
            SELECT * FROM recargas WHERE comprador = ?
            AND estado IN ('criando', 'pendente', 'creditado') ORDER BY rowid DESC LIMIT 12
            """,
            (comprador,),
        ).fetchall()

    def atualizar(self, identificador, **campos):
        atribuicoes = ", ".join(f"{campo} = ?" for campo in campos)
        with self.db:
            self.db.execute(
                f"UPDATE recargas SET {atribuicoes} WHERE id = ?", (*campos.values(), identificador),
            )
        return self.recarga(identificador)

    def creditar(self, recarga):
        with self.db:
            alterada = self.db.execute(
                """
                UPDATE recargas SET estado = 'creditado' WHERE id = ?
                AND estado IN ('pendente', 'substituido')
                """,
                (recarga["id"],),
            ).rowcount
            if alterada:
                self.db.execute("INSERT OR IGNORE INTO contas (id) VALUES (?)", (recarga["comprador"],))
                self.db.execute(
                    "UPDATE contas SET saldo = saldo + ? WHERE id = ?",
                    (recarga["valor"], recarga["comprador"]),
                )
        return self.recarga(recarga["id"])

    def a_conferir(self):
        agora = time.time()
        return self.db.execute(
            """
            SELECT * FROM recargas WHERE (estado = 'pendente' AND consultado <= ?)
            OR (estado = 'substituido' AND consultado <= ?)
            OR (estado = 'creditado' AND avisado = 0)
            ORDER BY consultado LIMIT 8
            """,
            (agora - 30, agora - 120),
        ).fetchall()
