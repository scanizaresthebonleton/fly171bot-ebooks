import json
import re
import unicodedata
from html import escape

from menus import formatar_valor


CAMPOS = {
    "titulo": ("💳", "Título", "Título do ebook | Atlas das histórias", set()),
    "edicao": ("🔢", "Edição", "Versão | 2ª edição", {"edicao", "versao", "volume", "ano"}),
    "publicacao": ("📅", "Publicação", "Data de publicação | 17/07/2026", {"data", "publicacao", "lancamento", "ano"}),
    "acesso": ("🔐", "Acesso", "Código ou link de acesso | codigo-do-ebook-001",
               {"acesso", "link", "leitura", "ler", "baixar"}),
    "idioma": ("🏳️", "Idioma", "Idioma da leitura | Português", {"idioma", "lingua", "linguagem"}),
    "editora": ("🏦", "Editora", "Selo editorial | Livros do Sul", {"editora", "selo", "editorial", "editor"}),
    "categoria": ("🏅", "Categoria", "Gênero | Ficção histórica", {"categoria", "genero", "tema", "assunto"}),
    "autor": ("👤", "Autoria", "Criador | Ana Santos",
              {"autor", "autora", "autoria", "escrito", "escrita", "criador", "criadora", "criacao"}),
    "traducao": ("👤", "Tradução", "Traduzido por | Rui Lima", {"traducao", "tradutor", "tradutora", "traduzido", "traduzida"}),
    "formato": ("🪪", "Formato", "Formato digital | EPUB", {"formato", "tipo", "arquivo", "extensao"}),
}
CAMPOS_OBRIGATORIOS = {"titulo", "idioma", "edicao", "acesso"}
COLUNAS_TXT_RESUMIDAS = (
    "titulo", "edicao", "publicacao", "acesso", "idioma", "editora", "categoria", "formato", "preco",
)


def ler_rotulo(chave, rotulo, *, validar=True, exigir_palavras=True):
    rotulo = rotulo.strip()
    if not 1 <= len(rotulo) <= 32 or any(not (letra.isalpha() or letra in " -/'’") for letra in rotulo):
        raise ValueError("Use um rótulo curto em palavras.")
    if validar:
        normalizado = unicodedata.normalize("NFKD", rotulo.casefold())
        palavras = set(re.findall(r"[a-z]+", normalizado.encode("ascii", "ignore").decode()))
        palavras_esperadas = CAMPOS[chave][3] if exigir_palavras else set()
        if palavras & {"cartao", "cpf", "cvv", "senha", "banco", "titular"} or (
            palavras_esperadas and not palavras & palavras_esperadas
        ):
            raise ValueError(f'Escolha um rótulo adequado ao campo {CAMPOS[chave][1]}.')
    return rotulo


def ler_campo(chave, entrada):
    rotulo, separador, valor = (parte.strip() for parte in entrada.partition("|"))
    if not separador or not valor:
        raise ValueError("Preencha o texto do campo.")
    rotulo = ler_rotulo(chave, rotulo)
    if chave == "acesso":
        if len(valor) > 256 or any(ord(letra) < 32 for letra in valor):
            raise ValueError("Use um código de acesso com até 256 caracteres.")
    elif chave == "idioma":
        if len(valor) > 40 or any(
            not (letra.isalpha() or letra in " /-()," or 0x1F1E6 <= ord(letra) <= 0x1F1FF)
            for letra in valor
        ):
            raise ValueError("Informe o idioma do ebook, por exemplo Português ou Inglês.")
    else:
        limite = 40 if chave == "edicao" else 60
        if (
            len(valor) > limite or any(ord(letra) < 32 for letra in valor)
            or re.search(r"\d{5,}", valor) or sum(letra.isdecimal() for letra in valor) > 8
        ):
            raise ValueError(f'Use um {CAMPOS[chave][1].lower()} curto para o ebook.')
    return {"rotulo": rotulo, "valor": valor}


def ler_aviso(texto, *, limite=1000):
    texto = texto.strip()
    if not 1 <= len(texto) <= limite:
        raise ValueError(f"Envie um aviso de até {limite} caracteres ou envie - para remover.")
    return texto


def serializar_ficha(ficha):
    campos_permitidos = CAMPOS.keys() | {"aviso"}
    if not CAMPOS_OBRIGATORIOS <= ficha.keys() <= campos_permitidos:
        raise ValueError("Preencha título, idioma, edição e acesso do ebook.")
    validada = {
        chave: ler_campo(chave, f'{ficha[chave]["rotulo"]} | {ficha[chave]["valor"]}')
        for chave in CAMPOS if chave in ficha
    }
    if "aviso" in ficha:
        validada["aviso"] = ler_aviso(ficha["aviso"])
    return json.dumps(validada, ensure_ascii=False)


def aplicar_rotulos(ficha, rotulos):
    return {
        chave: {**campo, "rotulo": rotulos[chave]} if chave in rotulos else campo
        for chave, campo in ficha.items()
    }


def ler_blocos_ebooks(texto, rotulos):
    aliases = {"preco": "preco", "preço": "preco"}
    for chave, (_, padrao, _, _) in CAMPOS.items():
        nomes = {chave, padrao, rotulos[chave]}
        for nome in nomes:
            alias = nome.casefold()
            if alias in aliases and aliases[alias] != chave:
                aliases[alias] = None
            else:
                aliases[alias] = chave
    registros = []
    ficha = {}
    inicio = 0
    for numero, linha in enumerate([*texto.splitlines(), ""], 1):
        if not linha.strip():
            if ficha:
                registros.append((inicio, [(chave, ficha[chave]) for chave in (*CAMPOS, "preco") if chave in ficha]))
                ficha = {}
            continue
        if not ficha:
            inicio = numero
        nome, separador, valor = linha.partition(":")
        chave = aliases.get(nome.strip().casefold())
        if not separador or not chave:
            raise ValueError(f"Linha {numero} · Use um rótulo conhecido e único, seguido de dois-pontos e do valor.")
        if chave in ficha:
            raise ValueError(f"Linha {numero} · O rótulo está repetido. Separe os ebooks com uma linha vazia.")
        ficha[chave] = valor.strip()
    return registros


def ler_colunas_ebooks(texto):
    linhas = [
        (numero, [valor.strip() for valor in linha.split("|")])
        for numero, linha in enumerate(texto.splitlines(), 1) if linha.strip()
    ]
    campos = tuple(CAMPOS)
    if linhas and _normalizar_nome_coluna(linhas[0][1][0]) == "titulo":
        numero, cabecalho = linhas.pop(0)
        cabecalho = [_normalizar_nome_coluna(valor) for valor in cabecalho]
        permitidos = CAMPOS.keys() | {"preco"}
        if len(set(cabecalho)) != len(cabecalho) or any(chave not in permitidos for chave in cabecalho):
            raise ValueError(f"Linha {numero} · Use chaves de campos conhecidas e sem duplicatas.")
        campos = tuple(cabecalho)
    elif linhas and len(linhas[0][1]) == len(COLUNAS_TXT_RESUMIDAS):
        campos = COLUNAS_TXT_RESUMIDAS
    registros = []
    for numero, valores in linhas:
        if len(valores) < len(campos):
            chave_faltante = campos[len(valores)]
            faltou = "Preço" if chave_faltante == "preco" else CAMPOS[chave_faltante][1]
            raise ValueError(f"Linha {numero} · Falta a coluna {faltou}. Use | para separar as colunas.")
        if len(valores) > len(campos):
            raise ValueError(f"Linha {numero} · Esperava {len(campos)} colunas, recebi {len(valores)}.")
        registros.append((numero, list(zip(campos, valores))))
    return registros


def _normalizar_nome_coluna(valor):
    valor = unicodedata.normalize("NFKD", valor.strip().casefold())
    valor = valor.encode("ascii", "ignore").decode()
    aliases = {
        "titulo": "titulo",
        "edicao": "edicao",
        "publicacao": "publicacao",
        "acesso": "acesso",
        "idioma": "idioma",
        "editora": "editora",
        "categoria": "categoria",
        "autor": "autor",
        "autoria": "autor",
        "traducao": "traducao",
        "formato": "formato",
        "preco": "preco",
    }
    return aliases.get(valor, valor)


def rotulos_txt_ebooks(rotulos):
    nomes = {}
    for chave, (_, padrao, _, _) in CAMPOS.items():
        try:
            nomes[chave] = ler_rotulo(chave, rotulos.get(chave, padrao), exigir_palavras=False)
        except ValueError:
            nomes[chave] = padrao
    return nomes


def formatar_txt_ebooks(texto, rotulos, *, preco_categoria=None):
    nomes = rotulos_txt_ebooks(rotulos)
    primeira = next((linha for linha in texto.splitlines() if linha.strip()), "")
    if ":" in primeira.partition("|")[0] and primeira.count("|") != len(COLUNAS_TXT_RESUMIDAS) - 1:
        registros = ler_blocos_ebooks(texto, nomes)
    else:
        registros = ler_colunas_ebooks(texto)
    if not registros:
        raise ValueError("O TXT precisa ter pelo menos um ebook.")

    fichas_formatadas = []
    lote = []
    pendencia = None
    for numero, campos in registros:
        linhas_ficha = []
        ficha = {}
        preco = preco_categoria
        for chave, valor in campos:
            if chave == "preco":
                if preco_categoria is not None:
                    continue
                valor_preco = re.sub(r"^r\$\s*", "", valor.strip(), flags=re.IGNORECASE)
                if not re.fullmatch(r"[0-9]{1,6}", valor_preco) or not int(valor_preco):
                    raise ValueError(f"Linha {numero} · Informe o preço em reais inteiros maiores que zero, como 20.")
                preco = int(valor_preco) * 100
                linhas_ficha.append(f"Preço: {formatar_valor(preco)}")
                continue
            emoji, padrao, _, _ = CAMPOS[chave]
            if not valor and chave != "titulo":
                continue
            try:
                campo = ler_campo(chave, f"{padrao} | {valor}")
            except ValueError as erro:
                raise ValueError(f"Linha {numero} · {padrao} · {erro}") from None
            ficha[chave] = campo
            linhas_ficha.append(f'{emoji} {nomes[chave]}: {campo["valor"]}')
        if preco_categoria is not None:
            linhas_ficha.append(f"Preço da categoria: {formatar_valor(preco_categoria)}")
        obrigatorios = [CAMPOS[chave][1] for chave in CAMPOS if chave in CAMPOS_OBRIGATORIOS and chave not in ficha]
        if preco is None:
            obrigatorios.append("Preço")
        if obrigatorios and pendencia is None:
            pendencia = f"Linha {numero} · Para importar, preencha {', '.join(obrigatorios)}."
        fichas_formatadas.append("\n".join(linhas_ficha))
        lote.append((ficha, preco))
    return "\n\n".join(fichas_formatadas) + "\n", lote, pendencia


def mostrar_ficha(ficha, *, previa=False):
    linhas = []
    for chave, (emoji, _, _, _) in CAMPOS.items():
        if chave == "autor" and not previa:
            if linhas and ("traducao" in ficha or "formato" in ficha):
                linhas.append("")
            continue
        if chave == "titulo" or chave not in ficha:
            continue
        campo = ficha[chave]
        rotulo, valor = campo["rotulo"], campo["valor"]
        if not previa:
            rotulo = escape(rotulo)
            valor = escape(valor)
        linhas.append(f"{emoji} {rotulo}: {valor}")
    return "\n".join(linhas)
