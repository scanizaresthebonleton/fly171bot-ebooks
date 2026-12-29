const copiar = document.querySelector("[data-copiar]");

if (copiar) {
  copiar.addEventListener("click", async () => {
    const codigo = document.querySelector("#codigo-pix");
    const feedback = document.querySelector("[data-feedback]");
    try {
      await navigator.clipboard.writeText(codigo.value);
      feedback.textContent = "Código copiado.";
    } catch {
      codigo.focus();
      codigo.select();
      feedback.textContent = "Código selecionado. Use a opção Copiar do seu dispositivo.";
    }
  });
}

const checkout = document.querySelector("[data-status-url]");
const formularioPix = document.querySelector("[data-gerar-pix]");

if (formularioPix) {
  formularioPix.addEventListener("submit", () => {
    const botao = formularioPix.querySelector("button");
    botao.disabled = true;
    botao.textContent = "Preparando Pix…";
  });
}

if (checkout && (checkout.dataset.estado === "pendente" || checkout.dataset.conectado !== "1")) {
  const verificar = async () => {
    try {
      const resposta = await fetch(checkout.dataset.statusUrl, { cache: "no-store" });
      if (!resposta.ok) return;
      const atual = await resposta.json();
      if (atual.estado !== checkout.dataset.estado || Number(atual.conectado) !== Number(checkout.dataset.conectado)) {
        window.location.reload();
      }
    } catch {
      // A próxima verificação tenta de novo após uma interrupção de rede.
    }
  };

  const agendar = async () => {
    if (!document.hidden) await verificar();
    window.setTimeout(agendar, 3000);
  };

  window.setTimeout(agendar, 3000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) verificar();
  });
}
