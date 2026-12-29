import json
import re
import socket
import ssl
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pagamentos import Cobranca, Confirmacao, ErroGateway


HOST = "app.hubgladepay.com"
API = f"https://{HOST}/v1"
ESTADOS = {
    "CREATED": "pendente",
    "PAID": "pendente",
    "SETTLED": "pago",
    "EXPIRED": "expirado",
    "FAILED": "cancelado",
    "REJECTED": "cancelado",
    "REFUNDED": "cancelado",
    "PARTIALLY_REFUNDED": "cancelado",
}

MOTIVOS_ACESSO = (
    (("somente leitura", "read only", "read-only"), "chave com permissão somente de leitura"),
    (("api key invalida", "chave invalida", "invalid api key"), "chave da API recusada"),
    (("revogada", "revoked"), "chave revogada"),
    (("ip nao autorizado", "ip not allowed", "ip not authorized", "allowlist"), "endereço IP sem autorização"),
    (("nao aprovada", "not approved"), "conta sem aprovação para a operação"),
    (("permissao", "permission", "escopo", "scope"), "permissão insuficiente"),
)


def motivo_http(erro):
    if erro.headers.get("CF-Mitigated", "").lower() == "challenge":
        return "desafio de segurança do Cloudflare"
    try:
        corpo = erro.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return "resposta de erro indisponível"
    try:
        resposta = json.loads(corpo)
    except ValueError:
        if "cloudflare" in corpo.lower():
            return "bloqueio HTML do Cloudflare"
        if "text/html" in erro.headers.get("Content-Type", "").lower():
            return "resposta HTML antes da API"
        return "resposta de erro fora do formato da API"
    mensagem = resposta.get("error", "") if isinstance(resposta, dict) else ""
    if isinstance(mensagem, str):
        normalizada = unicodedata.normalize("NFKD", mensagem.lower())
        normalizada = normalizada.encode("ascii", errors="ignore").decode()
        for indicadores, motivo in MOTIVOS_ACESSO:
            if any(indicador in normalizada for indicador in indicadores):
                return motivo
    return "recusa informada pela API"


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GladePay:
    def __init__(self, chave):
        if not re.fullmatch(r"gp_live_[A-Za-z0-9_-]+", chave):
            raise ValueError("Configure GLADEPAY_API_KEY com uma chave da API da GladePay.")
        self.chave = chave
        self.cliente = build_opener(SemRedirecionamento())

    def _requisitar(self, rota, dados=None):
        cabecalhos = {
            "Authorization": f"Bearer {self.chave}",
            "Accept": "application/json",
            "User-Agent": "Lume-Telegram/1.0",
        }
        corpo = None
        if dados is not None:
            cabecalhos["Content-Type"] = "application/json"
            corpo = json.dumps(dados).encode("utf-8")
        requisicao = Request(API + rota, data=corpo, headers=cabecalhos)
        try:
            with self.cliente.open(requisicao, timeout=8) as resposta:
                resultado = json.load(resposta)
        except HTTPError as erro:
            codigo = erro.code
            motivo = motivo_http(erro)
            erro.close()
            raise ErroGateway(f"GladePay respondeu com HTTP {codigo} ({motivo}).") from None
        except URLError as erro:
            motivo = erro.reason
            if isinstance(motivo, socket.gaierror):
                detalhe = "falha na resolução do domínio"
            elif isinstance(motivo, ssl.SSLError):
                detalhe = "falha na conexão TLS"
            elif isinstance(motivo, TimeoutError):
                detalhe = "tempo limite excedido"
            else:
                detalhe = "conexão indisponível"
            raise ErroGateway(f"GladePay indisponível. {detalhe.capitalize()}.") from None
        except TimeoutError:
            raise ErroGateway("GladePay indisponível. Tempo limite excedido.") from None
        except OSError:
            raise ErroGateway("GladePay indisponível. Falha de conexão.") from None
        except ValueError:
            raise ErroGateway("A resposta da GladePay não é um JSON válido.") from None
        if not isinstance(resultado, dict):
            raise ErroGateway("Resposta inesperada da GladePay.")
        return resultado

    def verificar_conexao(self):
        self._requisitar("/conta")

    def criar(self, referencia, valor_centavos, descricao, *, retorno=None) -> Cobranca:
        dados = {"amountCents": valor_centavos, "reference": referencia, "description": descricao}
        if retorno is not None:
            dados["redirectUrl"] = retorno
        resultado = self._requisitar("/deposito", dados)
        identificador = resultado.get("publicId")
        if resultado.get("ok") is not True and not identificador:
            # A primeira resposta ambígua pode não trazer o ID da cobrança já registrada.
            return self.recuperar_cobranca(referencia, valor_centavos)
        if (
            type(resultado.get("amountCents")) is not int
            or resultado["amountCents"] != valor_centavos
            or not isinstance(identificador, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identificador)
        ):
            raise ErroGateway("A GladePay retornou valor ou identificador de cobrança inválido.")
        pix = resultado.get("qrCodeText") if resultado.get("ok") is True else None
        checkout = self._url_checkout(resultado.get("checkoutUrl"))
        return Cobranca(identificador, self._texto_valido(pix), checkout,
                        self._texto_valido(resultado.get("expiresAt")))

    def cobrancas_recentes(self):
        return self._requisitar("/transacoes?type=DEPOSIT&perPage=20").get("rows") or []

    def recuperar_cobranca(self, referencia, valor_centavos, *, transacoes=None) -> Cobranca:
        if transacoes is None:
            transacoes = self.cobrancas_recentes()
        for transacao in transacoes:
            if (
                isinstance(transacao, dict)
                and transacao.get("reference") == referencia
                and transacao.get("type") == "DEPOSIT"
                and transacao.get("cryptoCurrency") is None
                and type(transacao.get("amountCents")) is int
                and transacao["amountCents"] == valor_centavos
                and isinstance(transacao.get("id"), str)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", transacao["id"])
            ):
                pix = transacao.get("pixCode") if transacao.get("status") == "CREATED" else None
                return Cobranca(
                    transacao["id"], self._texto_valido(pix),
                    expira_em=self._texto_valido(transacao.get("expiresAt")),
                )
        raise ErroGateway("A GladePay ainda não devolveu o identificador dessa cobrança.")

    @staticmethod
    def _texto_valido(texto):
        return texto if isinstance(texto, str) and texto.strip() else None

    def _url_checkout(self, checkout):
        if not isinstance(checkout, str):
            return None
        try:
            url = urlsplit(checkout)
        except ValueError:
            return None
        if url.scheme == "https" and url.netloc == HOST and re.fullmatch(
            r"/checkout/[A-Za-z0-9_-]+", url.path
        ):
            return checkout
        return None

    def consultar(self, cobranca_id) -> Confirmacao:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", cobranca_id):
            raise ErroGateway("Identificador de cobrança inválido.")
        rota = f"/transacoes/{cobranca_id}"
        detalhe = self._requisitar(rota)
        if detalhe.get("status") == "CREATED":
            consulta = urlencode({"txId": cobranca_id})
            status = self._requisitar(f"/deposito/status?{consulta}")
            if status.get("status") != "CREATED" or not detalhe.get("pixCode"):
                # Releia o detalhe quando mudar o estado ou o código ainda estiver indisponível.
                detalhe = self._requisitar(rota)
        valor = detalhe.get("amountCents")
        referencia = detalhe.get("reference")
        estado = ESTADOS.get(detalhe.get("status")) if isinstance(detalhe.get("status"), str) else None
        estornado = detalhe.get("refundedCents")
        if (
            detalhe.get("id") != cobranca_id
            or detalhe.get("type") != "DEPOSIT"
            or detalhe.get("cryptoCurrency") is not None
            or type(valor) is not int
            or valor <= 0
            or not isinstance(referencia, str)
            or not referencia
            or estado is None
            or type(estornado) is not int
            or estornado < 0
        ):
            raise ErroGateway("Detalhes da cobrança incompletos ou inconsistentes.")
        if estornado:
            estado = "cancelado"
        return Confirmacao(
            cobranca_id, valor, "BRL", estado, referencia,
            self._texto_valido(detalhe.get("pixCode")),
            self._texto_valido(detalhe.get("expiresAt")),
        )
