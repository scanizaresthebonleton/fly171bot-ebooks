import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4


class ErroTelegram(Exception):
    def __init__(self, metodo, codigo=None):
        super().__init__(f"Falha no Telegram em {metodo} ({codigo or 'conexão'}).")
        self.codigo = codigo


class Telegram:
    def __init__(self, token):
        self.url = f"https://api.telegram.org/bot{token}/"
        self.url_arquivos = f"https://api.telegram.org/file/bot{token}/"

    def chamar(self, metodo, **dados):
        return self._enviar_requisicao(metodo, json.dumps(dados).encode("utf-8"), "application/json")

    def _enviar_requisicao(self, metodo, conteudo, tipo):
        requisicao = Request(self.url + metodo, data=conteudo, headers={"Content-Type": tipo})
        try:
            with urlopen(requisicao, timeout=20) as resposta:
                corpo = json.load(resposta)
        except HTTPError as erro:
            codigo = erro.code
            erro.close()
            raise ErroTelegram(metodo, codigo) from None
        except (URLError, OSError, ValueError):
            raise ErroTelegram(metodo) from None

        if not isinstance(corpo, dict) or corpo.get("ok") is not True:
            raise ErroTelegram(metodo)
        return corpo["result"]

    def enviar(self, chat_id, texto, botoes=None, *, parse_mode=None):
        dados = {"chat_id": chat_id, "text": texto}
        if parse_mode is not None:
            dados["parse_mode"] = parse_mode
        if botoes:
            dados["reply_markup"] = {"inline_keyboard": botoes}
        return self.chamar("sendMessage", **dados)

    def baixar_arquivo(self, file_id, limite):
        metadados = self.chamar("getFile", file_id=file_id)
        caminho = metadados.get("file_path")
        if not caminho:
            raise ErroTelegram("getFile")
        try:
            with urlopen(self.url_arquivos + quote(caminho), timeout=20) as resposta:
                return resposta.read(limite + 1)
        except HTTPError as erro:
            erro.close()
            raise ErroTelegram("baixar arquivo", erro.code) from None
        except (URLError, OSError):
            raise ErroTelegram("baixar arquivo") from None

    def enviar_txt(self, chat_id, texto):
        limite = uuid4().hex
        corpo = (
            f'--{limite}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
            f'--{limite}\r\nContent-Disposition: form-data; name="document"; filename="ebooks-formatados.txt"\r\n'
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n{texto}\r\n--{limite}--\r\n"
        ).encode("utf-8")
        return self._enviar_requisicao("sendDocument", corpo, f"multipart/form-data; boundary={limite}")

    def enviar_foto(self, chat_id, png, legenda, botoes):
        limite = uuid4().hex
        campos = {
            "chat_id": str(chat_id),
            "caption": legenda,
            "parse_mode": "HTML",
            "reply_markup": json.dumps({"inline_keyboard": botoes}),
        }
        partes = [
            f'--{limite}\r\nContent-Disposition: form-data; name="{nome}"\r\n\r\n'
            f'{valor}\r\n'.encode("utf-8")
            for nome, valor in campos.items()
        ]
        partes += [
            f'--{limite}\r\nContent-Disposition: form-data; name="photo"; filename="pix.png"\r\n'
            'Content-Type: image/png\r\n\r\n'.encode("ascii"),
            png,
            f'\r\n--{limite}--\r\n'.encode("ascii"),
        ]
        return self._enviar_requisicao(
            "sendPhoto", b"".join(partes), f"multipart/form-data; boundary={limite}"
        )
