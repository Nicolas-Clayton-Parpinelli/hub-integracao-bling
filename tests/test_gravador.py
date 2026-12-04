from scripts.gravar_respostas import OCULTO, anonimizar


def test_anonimiza_dados_pessoais_e_mantem_estrutura():
    pedido = {
        "id": 123,
        "numero": 45,
        "total": 99.9,
        "contato": {
            "id": 7,
            "nome": "Maria da Silva",
            "numeroDocumento": "123.456.789-00",
            "tipoPessoa": "F",
        },
        "transporte": {
            "etiqueta": {"nome": "Maria", "endereco": "Rua X", "numero": "10", "cep": "16000-000"}
        },
        "itens": [{"codigo": "SKU-001", "quantidade": 2, "observacoes": "entregar à tarde"}],
    }
    r = anonimizar(pedido)
    assert r["id"] == 123 and r["numero"] == 45 and r["total"] == 99.9
    assert r["contato"]["nome"] == OCULTO
    assert r["contato"]["numeroDocumento"] == OCULTO
    assert r["contato"]["tipoPessoa"] == "F"
    assert set(r["transporte"]["etiqueta"].values()) == {OCULTO}
    assert r["itens"][0] == {"codigo": "SKU-001", "quantidade": 2, "observacoes": OCULTO}


def test_nao_inventa_valor_em_campo_vazio():
    assert anonimizar({"email": ""}) == {"email": ""}
