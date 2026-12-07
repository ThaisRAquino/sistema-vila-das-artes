"""Mudança de hospedagem: pasta de dados configurável, restaurar backup pela tela e redirecionamento."""
import io
import re
import os

import pytest

from app import create_app, db
from app.models import Associado, Usuario


def _app(pasta, **env):
    os.environ["VDA_INSTANCE"] = str(pasta)
    try:
        app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False})
    finally:
        os.environ.pop("VDA_INSTANCE", None)
    return app


def _backup_de(app, tmp_path):
    import backup
    antigos = (backup.INSTANCE, backup.PASTA_BACKUP)
    backup.INSTANCE, backup.PASTA_BACKUP = app.instance_path, str(tmp_path / "bk")
    try:
        return backup.fazer_backup(manter=1)
    finally:
        backup.INSTANCE, backup.PASTA_BACKUP = antigos


@pytest.fixture
def origem(tmp_path):
    app = _app(tmp_path / "antigo")
    with app.app_context():
        u = Usuario(nome="Presidente", login="pres", perfil="presidente")
        u.definir_senha("senha-forte-1")
        db.session.add(u)
        db.session.add(Associado(nome="Maria Teste", cpf="52998224725", situacao="ativo", numero_socio=1))
        db.session.commit()
    os.makedirs(os.path.join(app.instance_path, "fotos"), exist_ok=True)
    with open(os.path.join(app.instance_path, "fotos", "f1.jpg"), "wb") as f:
        f.write(b"foto")
    return app


def test_pasta_de_dados_vem_da_variavel(tmp_path):
    app = _app(tmp_path / "dados")
    assert app.instance_path == str(tmp_path / "dados")
    assert os.path.exists(tmp_path / "dados" / "vila_das_artes.db")


def test_restaura_backup_em_sistema_novo_com_codigo(origem, tmp_path, monkeypatch):
    zip_ = _backup_de(origem, tmp_path)
    novo = _app(tmp_path / "novo")
    c = novo.test_client()
    monkeypatch.delenv("VDA_TOKEN_RESTAURAR", raising=False)
    assert c.get("/restaurar-backup").status_code == 404  # sem código configurado, a página nem existe
    monkeypatch.setenv("VDA_TOKEN_RESTAURAR", "codigo-secreto")
    assert c.get("/restaurar-backup").status_code == 200
    with open(zip_, "rb") as f:
        r = c.post("/restaurar-backup", data={"arquivo": (io.BytesIO(f.read()), "b.zip"), "token": "errado", "confirmar": "1"},
                   content_type="multipart/form-data")
    with novo.app_context():
        assert db.session.execute(db.select(db.func.count(Usuario.id))).scalar() == 0
    with open(zip_, "rb") as f:
        r = c.post("/restaurar-backup", data={"arquivo": (io.BytesIO(f.read()), "b.zip"), "token": "codigo-secreto", "confirmar": "1"},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "Backup restaurado" in r.get_data(as_text=True), re.findall(r'class="mensagem[^"]*">([^<]*)', r.get_data(as_text=True))
    with novo.app_context():
        assert db.session.execute(db.select(Associado).filter_by(cpf="52998224725")).scalar_one().nome == "Maria Teste"
    assert open(os.path.join(novo.instance_path, "fotos", "f1.jpg"), "rb").read() == b"foto"
    # depois de restaurado (já tem equipe), o código não abre mais a página
    assert novo.test_client().get("/restaurar-backup").status_code == 404
    # e o presidente entra com a senha de sempre
    r = novo.test_client().post("/login", data={"login": "pres", "senha": "senha-forte-1"})
    assert r.status_code == 302


def test_recusa_zip_que_nao_e_backup(tmp_path, monkeypatch):
    import zipfile
    novo = _app(tmp_path / "novo")
    monkeypatch.setenv("VDA_TOKEN_RESTAURAR", "x")
    falso = io.BytesIO()
    with zipfile.ZipFile(falso, "w") as z:
        z.writestr("../../etc/passwd", "x")
    falso.seek(0)
    r = novo.test_client().post("/restaurar-backup", data={"arquivo": (falso, "b.zip"), "token": "x", "confirmar": "1"},
                                content_type="multipart/form-data", follow_redirects=True)
    assert "não tem o banco" in r.get_data(as_text=True)


def test_redireciona_para_endereco_novo(tmp_path):
    pasta = tmp_path / "antigo2"
    os.makedirs(pasta)
    (pasta / "redirecionar_para.txt").write_text("https://novo.exemplo.app/\n")
    app = _app(pasta)
    r = app.test_client().get("/associado/entrar?x=1")
    assert r.status_code == 302 and r.headers["Location"] == "https://novo.exemplo.app/associado/entrar?x=1"
    r = app.test_client().get("/")
    assert r.headers["Location"] == "https://novo.exemplo.app/"


def test_restaura_sem_codigo_so_com_liberacao_temporaria(origem, tmp_path, monkeypatch):
    zip_ = _backup_de(origem, tmp_path)
    novo = _app(tmp_path / "novo3")
    monkeypatch.delenv("VDA_TOKEN_RESTAURAR", raising=False)
    monkeypatch.setenv("VDA_PERMITIR_RESTAURAR", "1")
    c = novo.test_client()
    assert "Código de restauração" not in c.get("/restaurar-backup").get_data(as_text=True)
    with open(zip_, "rb") as f:
        r = c.post("/restaurar-backup", data={"arquivo": (io.BytesIO(f.read()), "b.zip"), "confirmar": "1"},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "Backup restaurado" in r.get_data(as_text=True)
    assert novo.test_client().get("/restaurar-backup").status_code == 404  # já tem equipe: fecha sozinho


def test_restaura_backup_em_partes(origem, tmp_path, monkeypatch):
    import zipfile
    zip_ = _backup_de(origem, tmp_path)
    parte_arquivos, parte_banco = tmp_path / "p1.zip", tmp_path / "p2.zip"
    with zipfile.ZipFile(zip_) as z, zipfile.ZipFile(parte_arquivos, "w") as a, zipfile.ZipFile(parte_banco, "w") as b:
        for nome in z.namelist():
            (a if nome.startswith(("instance/fotos", "instance/documentos", "instance/comprovantes")) else b).writestr(nome, z.read(nome))
    novo = _app(tmp_path / "novo4")
    monkeypatch.setenv("VDA_PERMITIR_RESTAURAR", "1")
    c = novo.test_client()
    r = c.post("/restaurar-backup", data={"arquivo": (open(parte_arquivos, "rb"), "p1.zip"), "confirmar": "1"},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Parte com fotos" in r.get_data(as_text=True)
    assert os.path.exists(os.path.join(novo.instance_path, "fotos", "f1.jpg"))
    r = c.post("/restaurar-backup", data={"arquivo": (open(parte_banco, "rb"), "p2.zip"), "confirmar": "1"},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Backup restaurado" in r.get_data(as_text=True)
    with novo.app_context():
        assert db.session.execute(db.select(Associado).filter_by(cpf="52998224725")).scalar_one()
