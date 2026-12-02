"""Área do associado: acesso pelo celular, termo de uso de dados e imagem, foto, carteirinha e comprovantes."""
import os
import secrets
import uuid
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from . import db, termo
from .models import Assembleia, Associado, Documento, Mensalidade
from .regras import competencia_atual, garantir_mensalidades, inicio_cobranca_extenso, proxima_assembleia, situacao
from .seguranca import bloqueado, limpar, registrar_falha
from .utils import cpf_valido, somente_digitos

bp = Blueprint("area", __name__, url_prefix="/associado")

CHAVE = "associado_id"
LETRAS_CODIGO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sem 0/O e 1/I para não confundir


# ---------- utilidades ----------

def pasta_fotos():
    pasta = os.path.join(current_app.instance_path, "fotos")
    os.makedirs(pasta, exist_ok=True)
    return pasta


DIAS_CODIGO = 7


def codigo_valido(associado, agora=None):
    agora = agora or datetime.now()
    return bool(associado.codigo_acesso and associado.codigo_expira_em and associado.codigo_expira_em > agora)


def gerar_codigo_acesso(associado, dias=DIAS_CODIGO, novo=False, por=None):
    """Código de primeiro acesso (ou para trocar a senha), gerado pela equipe.

    Se o associado já tem um código válido, o código CONTINUA O MESMO e só ganha mais 7 dias.
    Antes, cada clique em "Gerar código" criava um código diferente e o que já tinha sido mandado
    pelo WhatsApp parava de funcionar (parecia que o código "vencia" em menos de 7 dias).
    Um código diferente só é criado quando a equipe pede de propósito (novo=True).
    """
    agora = datetime.now()
    if novo or not codigo_valido(associado, agora):
        associado.codigo_acesso = "".join(secrets.choice(LETRAS_CODIGO) for _ in range(6))
        associado.codigo_gerado_em = agora
        associado.codigo_gerado_por = por
    associado.codigo_expira_em = agora + timedelta(days=dias)
    return associado.codigo_acesso


def limpar_codigo(texto):
    """Aceita o código digitado com espaço, traço ou letra minúscula (ex.: "ab3 k9x")."""
    return "".join(c for c in (texto or "").upper() if c.isalnum())


def salvar_foto(associado, arquivo):
    """Recorta em quadrado, reduz para 600 px e salva como JPG (remove dados ocultos da foto, como localização)."""
    if not arquivo or not arquivo.filename:
        return "Escolha uma foto."
    from .imagens import abrir_foto

    imagem = abrir_foto(arquivo.stream)
    if imagem is None:
        return "Não foi possível ler a imagem. Tire a foto de novo ou escolha outra da galeria."
    lado = min(imagem.size)
    esquerda, topo = (imagem.width - lado) // 2, (imagem.height - lado) // 2
    imagem = imagem.crop((esquerda, topo, esquerda + lado, topo + lado)).resize((600, 600))
    nome = f"{uuid.uuid4().hex}.jpg"
    imagem.save(os.path.join(pasta_fotos(), nome), "JPEG", quality=85)
    apagar_foto(associado)
    associado.foto = nome
    associado.foto_enviada_em = datetime.now()
    return None


def apagar_foto(associado):
    if associado.foto:
        caminho = os.path.join(pasta_fotos(), associado.foto)
        if os.path.exists(caminho):
            os.remove(caminho)
    associado.foto = None
    associado.foto_enviada_em = None


def associado_logado():
    associado_id = session.get(CHAVE)
    if not associado_id:
        return None
    associado = db.session.get(Associado, associado_id)
    if not associado or associado.situacao != "ativo" or not associado.tem_acesso:
        session.pop(CHAVE, None)
        return None
    return associado


def precisa_aceitar_termo(associado):
    return associado.termo_versao != termo.VERSAO or not associado.termo_aceito_em


def associado_required(view):
    @wraps(view)
    def envolvido(*args, **kwargs):
        associado = associado_logado()
        if not associado:
            return redirect(url_for("area.entrar"))
        if precisa_aceitar_termo(associado) and request.endpoint not in ("area.termo", "area.sair"):
            return redirect(url_for("area.termo"))
        return view(associado, *args, **kwargs)

    return envolvido


def chave_bloqueio(cpf):
    return "associado:" + (somente_digitos(cpf or "")[:11] or "vazio")


def buscar_por_cpf(cpf):
    cpf = somente_digitos(cpf)
    if not cpf_valido(cpf):
        return None
    return db.session.execute(db.select(Associado).filter_by(cpf=cpf, situacao="ativo")).scalar_one_or_none()


# ---------- entrar, primeiro acesso, sair ----------

@bp.route("/entrar", methods=["GET", "POST"])
def entrar():
    if associado_logado():
        return redirect(url_for("area.inicio"))
    if request.method == "POST":
        chave = chave_bloqueio(request.form.get("cpf"))
        if bloqueado(chave):
            flash("Muitas tentativas. Aguarde 15 minutos e tente de novo.", "erro")
            return render_template("area/entrar.html")
        associado = buscar_por_cpf(request.form.get("cpf"))
        if associado and associado.conferir_senha(request.form.get("senha", "")):
            limpar(chave)
            session.permanent = True
            session[CHAVE] = associado.id
            return redirect(url_for("area.inicio"))
        registrar_falha(chave)
        flash("CPF ou senha incorretos. Se é seu primeiro acesso, peça o código para a equipe.", "erro")
    return render_template("area/entrar.html")


@bp.route("/primeiro-acesso", methods=["GET", "POST"])
def primeiro_acesso():
    if request.method == "POST":
        chave = chave_bloqueio(request.form.get("cpf"))
        if bloqueado(chave):
            flash("Muitas tentativas. Aguarde 15 minutos e tente de novo.", "erro")
            return render_template("area/primeiro_acesso.html")
        associado = buscar_por_cpf(request.form.get("cpf"))
        codigo = limpar_codigo(request.form.get("codigo"))
        senha = request.form.get("senha", "")
        confere = bool(associado and associado.codigo_acesso and secrets.compare_digest(associado.codigo_acesso, codigo))
        valido = confere and codigo_valido(associado)
        if not valido:
            registrar_falha(chave)
            if confere:
                flash(f"Este código venceu em {associado.codigo_expira_em:%d/%m/%Y}. Peça um novo código para a equipe.", "erro")
            elif associado and associado.senha_hash and not associado.codigo_acesso:
                flash("Você já criou sua senha. Use a tela Entrar, com seu CPF e a senha. "
                      "Se esqueceu a senha, peça um código novo para a equipe.", "erro")
            else:
                flash("CPF ou código não conferem. Confira se digitou o código da última mensagem da associação "
                      "(se pediu mais de uma vez, vale só o mais recente). Se continuar, peça ajuda à equipe.", "erro")
        elif len(senha) < 6:
            flash("A senha precisa ter pelo menos 6 caracteres.", "erro")
        elif senha != request.form.get("confirmar"):
            flash("As senhas não são iguais.", "erro")
        else:
            associado.definir_senha(senha)
            associado.codigo_acesso = None
            associado.codigo_expira_em = None
            db.session.commit()
            limpar(chave)
            session.permanent = True
            session[CHAVE] = associado.id
            flash("Senha criada! Agora leia e aceite o termo de uso dos dados.", "ok")
            return redirect(url_for("area.termo"))
    return render_template("area/primeiro_acesso.html")


@bp.route("/sair", methods=["POST"])
def sair():
    session.pop(CHAVE, None)
    flash("Você saiu da área do associado.", "ok")
    return redirect(url_for("area.entrar"))


# ---------- termo ----------

@bp.route("/termo", endpoint="termo", methods=["GET", "POST"])
@associado_required
def termo_view(associado):
    if request.method == "POST":
        if not request.form.get("aceite_dados"):
            flash("Para usar a área do associado é preciso aceitar o uso dos dados.", "erro")
        else:
            associado.termo_aceito_em = datetime.now()
            associado.termo_versao = termo.VERSAO
            if request.form.get("aceite_imagem"):
                associado.imagem_autorizada_em = associado.imagem_autorizada_em or datetime.now()
            else:
                associado.imagem_autorizada_em = None
                apagar_foto(associado)  # sem autorização de imagem, a foto não fica guardada
            db.session.commit()
            flash("Termo aceito. Obrigado!", "ok")
            return redirect(url_for("area.inicio"))
    return render_template("area/termo.html", a=associado, termo=termo)



# ---------- início, foto e comprovantes ----------

@bp.route("/")
@associado_required
def inicio(associado):
    garantir_mensalidades(competencia_atual())
    inscricao = associado.data_inscricao or associado.criado_em.date()
    assembleias = db.session.execute(
        db.select(Assembleia).filter(Assembleia.data >= inscricao).order_by(Assembleia.data.desc()).limit(3)
    ).scalars().all()
    return render_template(
        "area/inicio.html",
        a=associado,
        s=situacao(associado),
        proxima=proxima_assembleia(),
        assembleias=assembleias,
        presentes={p.assembleia_id for p in associado.presencas},
        inicio_cobranca=inicio_cobranca_extenso(),
    )


def pode_mexer(documento):
    return documento.status == "pendente" or (documento.status == "em_analise" and documento.enviado_pelo_associado)


def documento_do_associado(associado, documento_id):
    documento = db.session.get(Documento, documento_id)
    if not documento or documento.associado_id != associado.id:
        abort(404)
    return documento


@bp.route("/documentos/<int:documento_id>/arquivo")
@associado_required
def ver_documento(associado, documento_id):
    """O associado vê o arquivo que ele mesmo enviou (enquanto está em análise)."""
    from .documentos import pasta_documentos

    documento = documento_do_associado(associado, documento_id)
    if not documento.arquivo or not pode_mexer(documento):
        abort(404)
    return send_from_directory(pasta_documentos(), documento.arquivo)


@bp.route("/documentos/<int:documento_id>/excluir", methods=["POST"])
@associado_required
def excluir_documento(associado, documento_id):
    """O associado apaga o arquivo que mandou por engano, antes da equipe conferir."""
    from .documentos import excluir_documento as excluir

    documento = documento_do_associado(associado, documento_id)
    if documento.status != "em_analise" or not documento.enviado_pelo_associado:
        flash("Este envio não pode mais ser excluído. Fale com a associação.", "aviso")
    else:
        excluir(documento)
        db.session.commit()
        flash(f"Envio de {documento.tipo} excluído. Você pode enviar de novo quando quiser.", "ok")
    return redirect(url_for("area.inicio") + "#documentos")


@bp.route("/documentos/<int:documento_id>", methods=["POST"])
@associado_required
def enviar_documento(associado, documento_id):
    """O associado anexa um documento que está faltando. Fica em análise até a equipe conferir."""
    from .documentos import salvar_documento

    documento = db.session.get(Documento, documento_id)
    if not documento or documento.associado_id != associado.id:
        abort(404)
    # Pode enviar o que está faltando ou trocar o arquivo que ele mesmo mandou e ainda não foi conferido
    if not pode_mexer(documento):
        flash("Este documento já foi conferido pela equipe. Para trocar, fale com a associação.", "aviso")
        return redirect(url_for("area.inicio") + "#documentos")
    erro = salvar_documento(documento, request.files.get("arquivo"), pelo_associado=True)
    if erro:
        flash(erro, "erro")
    else:
        db.session.commit()
        flash(f"{documento.tipo} enviado! A equipe vai conferir.", "ok")
    return redirect(url_for("area.inicio") + "#documentos")


@bp.route("/foto", methods=["POST"])
@associado_required
def enviar_foto(associado):
    if not associado.imagem_autorizada_em:
        flash("Para enviar a foto, autorize o uso da imagem no termo.", "erro")
        return redirect(url_for("area.termo"))
    erro = salvar_foto(associado, request.files.get("foto"))
    if erro:
        flash(erro, "erro")
    else:
        db.session.commit()
        flash("Foto atualizada!", "ok")
    return redirect(url_for("area.inicio"))


@bp.route("/foto/remover", methods=["POST"])
@associado_required
def remover_foto(associado):
    apagar_foto(associado)
    db.session.commit()
    flash("Foto removida.", "ok")
    return redirect(url_for("area.inicio"))


@bp.route("/foto.jpg")
@associado_required
def minha_foto(associado):
    if not associado.foto:
        abort(404)
    return send_from_directory(pasta_fotos(), associado.foto)


@bp.route("/qr.png")
@associado_required
def meu_qr(associado):
    import io

    import qrcode
    from flask import send_file

    buffer = io.BytesIO()
    qrcode.make(associado.qr_codigo, box_size=8, border=2).save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png")


@bp.route("/mensalidades/<int:mensalidade_id>/comprovante", methods=["POST"])
@associado_required
def enviar_comprovante(associado, mensalidade_id):
    from .mensalidades import salvar_comprovante

    m = db.session.get(Mensalidade, mensalidade_id)
    if not m or m.associado_id != associado.id:
        abort(404)
    if m.status not in ("aberta", "recusada", "pendente"):
        flash("Esta mensalidade não está aguardando comprovante.", "aviso")
        return redirect(url_for("area.inicio"))
    nome, erro = salvar_comprovante(request.files.get("comprovante"))
    if erro:
        flash(erro, "erro")
        return redirect(url_for("area.inicio"))
    m.comprovante = nome
    m.forma = "pix"
    m.status = "em_analise"
    m.enviado_em = datetime.now()
    m.registrado_por_id = None  # enviado pelo próprio associado
    m.motivo_recusa = None
    db.session.commit()
    flash(f"Comprovante de {m.mes_ano} enviado! A equipe vai conferir e validar.", "ok")
    return redirect(url_for("area.inicio"))
