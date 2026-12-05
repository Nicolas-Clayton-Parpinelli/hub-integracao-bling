from app.pedidos.assinatura import assinar, verificar

CORPO = b'{"id_externo": "LOJA-000001"}'


def _cab(segredo="s3gredo", corpo=CORPO, ts=1_000_000):
    return assinar(segredo, corpo, ts)


def test_assinatura_valida():
    h = _cab()
    assert verificar(
        "s3gredo", CORPO, h["X-Loja-Timestamp"], h["X-Loja-Assinatura"], agora=1_000_010
    )


def test_segredo_errado():
    h = _cab(segredo="outro")
    assert not verificar(
        "s3gredo", CORPO, h["X-Loja-Timestamp"], h["X-Loja-Assinatura"], agora=1_000_000
    )


def test_corpo_alterado_no_caminho():
    h = _cab()
    alterado = b'{"id_externo": "LOJA-999999"}'
    assert not verificar(
        "s3gredo", alterado, h["X-Loja-Timestamp"], h["X-Loja-Assinatura"], agora=1_000_000
    )


def test_reenvio_de_requisicao_antiga_e_recusado():
    h = _cab()
    assert not verificar(
        "s3gredo", CORPO, h["X-Loja-Timestamp"], h["X-Loja-Assinatura"], agora=1_000_301
    )


def test_trocar_o_timestamp_invalida_a_assinatura():
    h = _cab()
    assert not verificar("s3gredo", CORPO, "1000005", h["X-Loja-Assinatura"], agora=1_000_005)


def test_campos_faltando():
    assert not verificar("s3gredo", CORPO, "", "", agora=0)
    assert not verificar("", CORPO, "1", "sha256=x", agora=1)
    assert not verificar("s3gredo", CORPO, "abc", "sha256=x", agora=1)


def test_assinatura_de_um_sentido_nao_vale_no_outro():
    h = assinar(
        "s3gredo", CORPO, 1_000_000, contexto="hub->loja PUT /api/produtos/X", prefixo="X-Hub"
    )
    ts, sig = h["X-Hub-Timestamp"], h["X-Hub-Assinatura"]
    assert verificar(
        "s3gredo", CORPO, ts, sig, agora=1_000_000, contexto="hub->loja PUT /api/produtos/X"
    )
    assert not verificar("s3gredo", CORPO, ts, sig, agora=1_000_000)  # loja->hub
    assert not verificar(
        "s3gredo", CORPO, ts, sig, agora=1_000_000, contexto="hub->loja PUT /api/produtos/Y"
    )
