def formatar_valor(centavos):
    reais, resto = divmod(centavos, 100)
    inteiro = f"R$ {reais:,}".replace(",", ".")
    return f"{inteiro},{resto:02d}" if resto else inteiro


def botao(texto, callback):
    return {"text": texto, "callback_data": callback}
