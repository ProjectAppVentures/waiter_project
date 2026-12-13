"""Valida el contrato de respaldo antes de usar el motor de la copia."""

import hashlib
import sys

import pytest
from test_lanzador_qa import ROOT, write_private

sys.path.insert(0, str(ROOT / "scripts/calidad"))
import lanzador_qa as launcher
from restaurar_qa import ProfileError, mysql_version, snapshot_manifest, verified_dump


def manifest():
    return {"version": 1, "synthetic": True, "case": "WT-005-C02", "dump_sha256": "a" * 64,
            "source": {"copy": "copia-origen", "sha": "b" * 40, "mysql": "8.4.13", "schema": "c" * 64,
                       "receipt_sha256": "d" * 64},
            "scenario": {"actor": "mesero", "actor_id": 4, "shift": 1, "visit": "0" * 8 + "-0000-0000-0000-" + "0" * 12,
                         "order": "1" * 8 + "-1111-1111-1111-" + "1" * 12,
                         "tables": {"principal": 1, "otra_mesa": 2, "otra_sede": 3, "otra_organizacion": 4}}}


@pytest.mark.parametrize("field", ("dump_sha256", "source", "scenario"))
def test_el_manifiesto_rechaza_ausencia_de_datos_de_admision(tmp_path, field):
    # Falla si el operador puede usar un respaldo sin procedencia, huella o datos de admisión.
    path = tmp_path / "snapshot.json"
    data = manifest()
    write_private(path, data)
    config = {"snapshot_ref": str(path), "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "origin_receipt_sha256": data["source"]["receipt_sha256"]}
    assert snapshot_manifest(config)["source"]["sha"] == "b" * 40
    del data[field]
    write_private(path, data)
    with pytest.raises(ProfileError, match="huella del manifiesto"):
        snapshot_manifest(config)
    config["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ProfileError, match="manifiesto"):
        snapshot_manifest(config)



def test_huella_de_custodia_no_se_toma_del_propio_respaldo(tmp_path):
    # Falla si basta cambiar el manifiesto y su huella para reemplazar la autorización de custodia.
    path = tmp_path / "snapshot.json"
    data = manifest()
    data["source"]["receipt_sha256"] = "e" * 64
    write_private(path, data)
    config = {"snapshot_ref": str(path), "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "origin_receipt_sha256": "d" * 64}
    with pytest.raises(ProfileError, match="custodia esperada"):
        snapshot_manifest(config)


def test_volcado_comprobado_es_el_mismo_flujo_que_se_importa(tmp_path):
    # Falla si una huella incorrecta o un enlace permite abrir un flujo de importación.
    original = tmp_path / "snapshot.sql"
    original.write_bytes(b"datos ficticios")
    original.chmod(0o600)
    with pytest.raises(ProfileError, match="huella"), verified_dump(original, "0" * 64):
        pytest.fail("Un volcado alterado llegó al importador.")
    expected = hashlib.sha256(original.read_bytes()).hexdigest()
    with verified_dump(original, expected) as stream:
        original.write_bytes(b"otro contenido")
        assert stream.read() == b"datos ficticios"
    symlink = tmp_path / "enlace.sql"
    symlink.symlink_to(original)
    with pytest.raises(ProfileError, match="volcado privado"), verified_dump(symlink, expected):
        pytest.fail("Un enlace llegó al importador.")


def test_mysql_compatible_compara_version_del_motor():
    # Falla si se acepta un motor anterior o una familia que no se comprobó.
    assert mysql_version("8.4.13") > mysql_version("8.4.9-Community")
    with pytest.raises(ProfileError, match="MySQL 8.4"):
        mysql_version("8.0.43")



def test_permiso_literal_del_restaurador_viaja_por_entrada_protegida(monkeypatch):
    # Falla si el permiso altera los guiones bajos o expone la credencial en argumentos.
    mount = object.__new__(launcher.Mount)
    mount.docker = ["docker", "--host", "unix:///privado.sock"]
    calls = []
    def capture(args, **kwargs):
        calls.append((args, kwargs))
        return launcher.subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(launcher.subprocess, "run", capture)
    config = {"db": {"container_id": "ficticio", "user": "waiter_qa", "name": "test_waiter_qa_ficticio"}}
    secret = "ficticia'con\\barras"
    mount.grant_restore_database(config, "raiz-ficticia", secret)
    (command, options), = calls
    assert command[:7] == ["docker", "--host", "unix:///privado.sock", "exec", "-i", "--env", "MYSQL_PWD"]
    assert options["env"]["MYSQL_PWD"] == "raiz-ficticia" and secret not in command
    assert "NO_BACKSLASH_ESCAPES" in options["input"]
    assert "IDENTIFIED BY 'ficticia''con\\barras'" in options["input"]
    assert "ON `test_waiter_qa_ficticio`.* TO 'waiter_qa'@'%'" in options["input"]
