from dataclasses import dataclass
from io import BytesIO
from typing import Literal, Protocol

import qrcode
from qrcode.image.pure import PyPNGImage


def imagem_pix(codigo: str) -> BytesIO:
    imagem = qrcode.make(codigo, image_factory=PyPNGImage, box_size=10)
    arquivo = BytesIO()
    imagem.save(arquivo)
    arquivo.seek(0)
    return arquivo


class ErroGateway(Exception):
    """A operação pode ser tentada novamente com a mesma referência."""


@dataclass(frozen=True)
class Cobranca:
    id: str
    copia_e_cola: str | None
    checkout_url: str | None = None
    expira_em: str | None = None


@dataclass(frozen=True)
class Confirmacao:
    id: str
    valor_centavos: int
    moeda: str
    status: Literal["pendente", "pago", "expirado", "cancelado"]
    referencia: str | None = None
    copia_e_cola: str | None = None
    expira_em: str | None = None


class GatewayPix(Protocol):
    def criar(self, referencia: str, valor_centavos: int, descricao: str) -> Cobranca:
        """Cria ou recupera a mesma cobrança ao repetir a referência."""
        ...

    def consultar(self, cobranca_id: str) -> Confirmacao:
        """Consulta o pagamento diretamente na API autenticada da gateway."""
        ...


class GatewaySimulada:
    def criar(self, referencia: str, valor_centavos: int, descricao: str) -> Cobranca:
        return Cobranca(referencia, "Simulação: nenhum Pix real foi emitido.")

    def consultar(self, cobranca_id: str) -> Confirmacao:
        raise ErroGateway("Use /simular no bot para confirmar um pedido de teste.")
