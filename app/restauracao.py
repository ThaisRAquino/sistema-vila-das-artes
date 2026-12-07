"""Restaurar um backup (.zip) pela tela: usado para mudar o sistema de hospedagem sem perder nada.

Quem pode:
  - o presidente, logado; ou
  - num sistema recém-instalado (sem nenhum usuário da equipe), quem souber o código definido
    na variável de ambiente VDA_TOKEN_RESTAURAR da hospedagem; ou, só enquanto a variável
    VDA_PERMITIR_RESTAURAR=1 estiver ligada (apague logo depois de restaurar), sem código.

O banco que existia antes é guardado em instance/antes-da-restauracao-AAAA-MM-DD-HHMM.db.
"""
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, logout_user

from . import db

bp = Blueprint("restauracao", __name__)

PASTAS = ("fotos", "comprovantes", "documentos")


def _sem_equipe():
    from .models import Usuario
    try:
        return db.session.execute(db.select(db.func.count(Usuario.id))).scalar() == 0
    except Exception:
        return True


def _pode_restaurar(token):
    if current_user.is_authenticated and getattr(current_user, "presidente", False):
        return True
    if not _sem_equipe():
        return False
    if _liberado_sem_codigo():
        return True
    esperado = os.environ.get("VDA_TOKEN_RESTAURAR", "")
    return bool(esperado) and secrets.compare_digest(esperado, token or "")


def _liberado_sem_codigo():
    return os.environ.get("VDA_PERMITIR_RESTAURAR", "").lower() in ("1", "sim", "true")


def _conferir_banco(caminho):
    conexao = sqlite3.connect(caminho)
    try:
        if conexao.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return "O banco de dados do backup está danificado."
        tabelas = {t[0] for t in conexao.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"usuarios", "associados"} <= tabelas:
            return "Este arquivo não parece ser um backup do Sistema Vila das Artes."
    finally:
        conexao.close()
    return None


def restaurar_zip(caminho_zip, instance):
    """Restaura o backup na pasta instance. Devolve uma mensagem de erro ou None."""
    with zipfile.ZipFile(caminho_zip) as zipado, tempfile.TemporaryDirectory() as tmp:
        nomes = zipado.namelist()
        for nome in nomes:  # só aceita arquivos dentro de instance/, sem truques de caminho
            if not nome.startswith("instance/") or ".." in nome.split("/") or os.path.isabs(nome):
                return f"O backup tem um arquivo fora do lugar: {nome}"
        tem_banco = "instance/vila_das_artes.db" in nomes
        # Backup grande pode vir em partes: as partes sem o banco só trazem fotos/documentos/comprovantes.
        so_arquivos = not tem_banco and nomes and all(n.split("/")[1] in PASTAS for n in nomes if not n.endswith("/"))
        if not tem_banco and not so_arquivos:
            return "Este arquivo não tem o banco de dados (instance/vila_das_artes.db)."
        zipado.extractall(tmp)
        origem = os.path.join(tmp, "instance")
        if tem_banco:
            erro = _conferir_banco(os.path.join(origem, "vila_das_artes.db"))
            if erro:
                return erro
            db.session.remove()
            db.engine.dispose()
            banco = os.path.join(instance, "vila_das_artes.db")
            if os.path.exists(banco):
                shutil.copy2(banco, os.path.join(instance, f"antes-da-restauracao-{datetime.now():%Y-%m-%d-%H%M}.db"))
            shutil.copy2(os.path.join(origem, "vila_das_artes.db"), banco)
        for pasta in PASTAS:
            de = os.path.join(origem, pasta)
            if os.path.isdir(de):
                para = os.path.join(instance, pasta)
                os.makedirs(para, exist_ok=True)
                for raiz, _, arquivos in os.walk(de):
                    destino = os.path.join(para, os.path.relpath(raiz, de))
                    os.makedirs(destino, exist_ok=True)
                    for arquivo in arquivos:
                        shutil.copy2(os.path.join(raiz, arquivo), os.path.join(destino, arquivo))
        chave = os.path.join(origem, "secret_key")
        if os.path.exists(chave) and not os.environ.get("SECRET_KEY"):
            shutil.copy2(chave, os.path.join(instance, "secret_key"))
            with open(chave) as f:
                current_app.secret_key = f.read().strip()
    if not tem_banco:
        return None
    from . import _atualizar_banco
    _atualizar_banco()  # acrescenta colunas de versões mais novas, se o backup for antigo
    return None


@bp.route("/restaurar-backup", methods=["GET", "POST"])
def restaurar():
    if not current_user.is_authenticated and not (
            (os.environ.get("VDA_TOKEN_RESTAURAR") or _liberado_sem_codigo()) and _sem_equipe()):
        abort(404)
    if current_user.is_authenticated and not getattr(current_user, "presidente", False):
        abort(403)
    if request.method == "POST":
        request.max_content_length = 1024 * 1024 * 1024  # o backup tem fotos: aceita até 1 GB
        if not _pode_restaurar(request.form.get("token")):
            flash("Código de restauração incorreto.", "erro")
            return redirect(url_for("restauracao.restaurar"))
        if request.form.get("confirmar") != "1":
            flash("Marque a confirmação para restaurar.", "erro")
            return redirect(url_for("restauracao.restaurar"))
        arquivo = request.files.get("arquivo")
        if not arquivo or not arquivo.filename.lower().endswith(".zip"):
            flash("Escolha o arquivo .zip do backup.", "erro")
            return redirect(url_for("restauracao.restaurar"))
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            arquivo.save(tmp)
            caminho = tmp.name
        try:
            with zipfile.ZipFile(caminho) as z:
                so_arquivos = "instance/vila_das_artes.db" not in z.namelist()
        except zipfile.BadZipFile:
            so_arquivos = False
        try:
            erro = restaurar_zip(caminho, current_app.instance_path)
        except zipfile.BadZipFile:
            erro = "O arquivo não é um .zip válido."
        finally:
            os.remove(caminho)
        if erro:
            flash(erro, "erro")
            return redirect(url_for("restauracao.restaurar"))
        if so_arquivos:
            flash("Parte com fotos e documentos restaurada. Envie a próxima parte (a do banco de dados por último).", "ok")
            return redirect(url_for("restauracao.restaurar"))
        if current_user.is_authenticated:
            logout_user()
        flash("Backup restaurado. Entre com o seu usuário e senha de sempre.", "ok")
        return redirect(url_for("auth.login"))
    return render_template("restaurar.html", precisa_token=not current_user.is_authenticated and not _liberado_sem_codigo())
