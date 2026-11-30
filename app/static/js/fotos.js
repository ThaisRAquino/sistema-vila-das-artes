/* Prepara o arquivo no próprio celular antes de enviar: reduz fotos (máx. 1600 px, JPG) e
   copia PDFs e outros arquivos para a memória, para o envio não falhar com arquivos do Google Drive.
   Fotos de celular costumam ter de 3 a 15 MB; reduzidas ficam com cerca de 300 KB e o envio é rápido
   mesmo com internet fraca. Se o navegador não conseguir abrir a foto (ex.: HEIC no Android),
   o arquivo original é enviado e o servidor converte. Vale para <input type="file" data-reduzir>. */
(function () {
  var MAX = 1600;

  function reduzir(arquivo) {
    if (!arquivo || !/^image\//.test(arquivo.type) || !window.createImageBitmap) return Promise.resolve(null);
    return createImageBitmap(arquivo, { imageOrientation: "from-image" }).then(function (bmp) {
      var escala = Math.min(1, MAX / Math.max(bmp.width, bmp.height));
      var canvas = document.createElement("canvas");
      canvas.width = Math.round(bmp.width * escala);
      canvas.height = Math.round(bmp.height * escala);
      canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
      return new Promise(function (ok) { canvas.toBlob(ok, "image/jpeg", 0.85); });
    }).then(function (blob) {
      if (!blob) return null;
      var nome = (arquivo.name || "foto").replace(/\.[^.]+$/, "") + ".jpg";
      return new File([blob], nome, { type: "image/jpeg" });
    }).catch(function () { return null; });
  }

  // Copia o arquivo para a memória do celular logo que ele é escolhido.
  // Arquivos escolhidos do Google Drive (ou de outra nuvem) às vezes "somem" antes do envio e o Chrome
  // mostra "Não foi possível acessar seu arquivo – ERR_UPLOAD_FILE_CHANGED". Com a cópia, o envio usa
  // o arquivo já lido e não depende mais do Drive.
  function copiar(arquivo) {
    if (!arquivo.arrayBuffer) return Promise.resolve(arquivo);
    return arquivo.arrayBuffer().then(function (bytes) {
      return new File([bytes], arquivo.name || "arquivo", { type: arquivo.type || "application/octet-stream" });
    });
  }

  function trocar(campo, arquivo) {
    if (!window.DataTransfer) return;
    try {
      var dt = new DataTransfer();
      dt.items.add(arquivo);
      campo.files = dt.files;
    } catch (erro) { /* navegador antigo: envia como está */ }
  }

  function avisar(campo, texto) {
    var aviso = campo.parentNode.querySelector(".aviso-arquivo");
    if (!aviso) {
      aviso = document.createElement("span");
      aviso.className = "aviso-arquivo";
      aviso.setAttribute("role", "alert");
      aviso.style.cssText = "flex-basis: 100%; font-size: 13px; color: var(--risco-texto, #B42318)";
      campo.parentNode.insertBefore(aviso, campo.nextSibling);
    }
    aviso.textContent = texto;
    aviso.hidden = !texto;
  }

  document.addEventListener("change", function (e) {
    var campo = e.target;
    if (!campo.matches || !campo.matches('input[type="file"][data-reduzir]') || !campo.files.length) return;
    var original = campo.files[0];
    var form = campo.form, botao = form && form.querySelector('[type="submit"]');
    var texto = botao && botao.textContent;
    avisar(campo, "");
    if (botao) { botao.disabled = true; botao.textContent = "Preparando o arquivo…"; }
    reduzir(original).then(function (menor) {
      if (menor && menor.size < original.size) return menor;
      return copiar(original);
    }).then(function (pronto) {
      if (pronto !== original) trocar(campo, pronto);
    }).catch(function () {
      campo.value = "";
      avisar(campo, "Não foi possível abrir este arquivo. Se ele está no Google Drive, baixe para o celular primeiro (no Drive: ⋮ → Fazer download) e escolha de novo, ou tire uma foto do documento.");
    }).finally(function () {
      if (botao) { botao.disabled = false; botao.textContent = texto; }
    });
  });

  // Mostra que está enviando (evita tocar duas vezes com internet lenta)
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.querySelector('input[type="file"][data-reduzir]')) return;
    var botao = form.querySelector('[type="submit"]');
    if (botao) { setTimeout(function () { botao.disabled = true; botao.textContent = "Enviando…"; }, 0); }
  });
})();
