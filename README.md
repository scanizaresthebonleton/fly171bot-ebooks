# Lume · Loja de ebooks com Pix e Telegram

O bot abre o menu da Lume em `/start`. O cliente recarrega o saldo pelo QR Code ou Pix copia e cola da GladePay e usa o saldo para comprar. O bot credita cada Pix depois da confirmação e entrega o ebook na conversa. Os arquivos de compras confirmadas podem ser baixados de novo em **Minha conta → Minha biblioteca**.

`/pix` abre a tela de recarga. `/pix 20` gera uma cobrança de R$ 20 na conversa. As recargas aceitam valores inteiros entre R$ 10 e R$ 500. Os preços do catálogo também são em reais inteiros.

O endereço público do serviço aponta para o bot. Os links de pedidos anteriores emitidos pelo checkout externo continuam permitindo a conclusão desses pedidos.

## Rodar a demonstração

Requer Python 3.10 ou mais recente.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python web.py --simulacao --port 3000
```

Abra `http://127.0.0.1:3000`. Escolha o pacote, clique em **Gerar Pix**, conecte o Telegram de teste e clique em **Simular pagamento**. Esse modo usa um banco independente e QR Codes de demonstração.

## Railway pelo iPhone

O projeto pode ser publicado como um único serviço Docker. O serviço usa a porta fornecida pelo Railway para a verificação de saúde e inicia o bot no mesmo contêiner. Anexe um volume persistente, por exemplo em `/dados`, para guardar os pedidos. Use uma instância desse serviço.

No Safari, abra o projeto do Railway, toque no serviço e vá a **Variables → New Variable**. Adicione `TELEGRAM_BOT_TOKEN` e `GLADEPAY_API_KEY`, com um segredo por variável. No menu de cada uma, use **Seal** para ocultar seu valor depois de salvar. Clique em **Deploy** se o Railway mostrar mudanças pendentes. [Variáveis no Railway](https://docs.railway.com/variables)

Para ativar as vendas, adicione `BOT_CATALOGO_JSON` com o conteúdo JSON do catálogo real, seguindo o formato de `catalogo.exemplo.json`. O serviço identifica o nome do bot pelo token e verifica o acesso administrativo a cada grupo ou canal. A página mostra que a loja está em preparação enquanto esses dados estiverem ausentes ou inválidos.

## Cadastrar ebooks no Telegram

Configure `BOT_ADMIN_ID` no Railway com o ID numérico da conta responsável pela loja. O comando `/id` mostra esse número a quem o envia. Com o ID configurado, use `/admin → Ebook em arquivo`, envie o PDF ou EPUB como arquivo, informe o título e o preço e confirme a publicação. O arquivo fica no Telegram e o bot guarda a referência no volume persistente. O painel também permite ocultar itens do catálogo. Compras anteriores continuam disponíveis na biblioteca.

Em **`/admin` → Nomes padrão dos campos**, escolha um campo e envie o nome que o bot vai exibir nas próximas compras. As compras anteriores guardam os nomes usados no momento da compra.

Para entregar uma ficha na conversa, use **`/admin` → Ebook em texto**. Toque em um campo e envie o valor daquele ebook. Preencha título, edição, link de leitura e idioma, informe o preço e publique. Os demais campos são opcionais e podem ser removidos com `-`. Em **Gerenciar itens → Editar texto**, ajuste os campos de um item publicado. A ficha comprada fica no histórico e o bot gera o resumo na hora da compra.

Use **`/admin` → ⚠️ Aviso padrão** para definir uma mensagem para todas as próximas compras de ebooks em texto, PDF ou EPUB. Envie `-` para desativar. Quando o aviso padrão está desativado, a entrega em texto mostra o aviso configurado na ficha do ebook, se preenchido.

Em **`/admin` → Gifts de saldo → Criar gift**, informe o valor inteiro por resgate, o limite de pessoas diferentes e quantas vezes cada pessoa pode resgatar. Compartilhe o comando `/resgatar CÓDIGO`. O código credita a carteira e a lista de gifts mostra quantas pessoas o usaram.

Em **Gifts de saldo → Desativar gift**, envie o código ou cole o comando `/resgatar CÓDIGO` e confirme. O bloqueio vale para novos resgates.

Defina `BOT_SUPORTE` e `BOT_REFERENCIAS` com os links do Telegram quando esses destinos estiverem prontos.

## Configurar a operação real

1. Copie `catalogo.exemplo.json` para `catalogo.json`. Informe o nome, o preço em centavos e o ID de cada grupo ou canal privado. Mantenha um identificador estável para cada pacote.
2. Crie o bot com [BotFather](https://t.me/BotFather) e adicione-o como administrador dos grupos ou canais, com permissão para convidar pessoas e aprovar solicitações.
3. No painel da GladePay, configure uma chave da API com acesso à criação e à consulta de depósitos. Guarde a chave e o token do bot como segredos do ambiente de execução.
4. Execute o site e o bot no mesmo host ou volume, com acesso de leitura e escrita ao mesmo arquivo SQLite persistente. Exponha o site por HTTPS para receber pedidos. Mantenha uma instância do bot ativa para consultar a GladePay e processar eventos do Telegram.

| Variável | Serviço | Uso |
| --- | --- | --- |
| `BOT_CATALOGO` | Bot e site | Caminho para o catálogo real em JSON, quando `BOT_CATALOGO_JSON` não for usada |
| `BOT_CATALOGO_JSON` | Bot e Railway | Catálogo real como JSON |
| `TELEGRAM_BOT_USERNAME` | Checkout externo | Nome de usuário do bot quando `web.py` for executado separadamente |
| `GLADEPAY_API_KEY` | Site e bot | Chave da API da GladePay |
| `BOT_BANCO` | Site e bot | Caminho compartilhado para o SQLite. Padrão `dados/vendas.sqlite3` |
| `TELEGRAM_BOT_TOKEN` | Bot | Token fornecido pelo BotFather |

Com as variáveis configuradas, inicie estes serviços separadamente:

```bash
.venv/bin/python web.py --host 0.0.0.0 --port 3000
.venv/bin/python bot.py
```

O site usa `POST /v1/deposito` para emitir um único Pix por pedido, mesmo em novas tentativas. O bot consulta as cobranças pendentes e verifica identificador, referência, valor e status liquidado (`SETTLED`) antes de criar o convite. O comando `/pedidos` recupera os acessos já adquiridos. [Referência da API GladePay](https://app.hubgladepay.com/docs/referencia)

## Testes

```bash
.venv/bin/python -m unittest -v
```

Os testes usam respostas simuladas para verificar a criação do QR, novas tentativas, vínculos de conta, divergências de pagamento e entrega automática.
