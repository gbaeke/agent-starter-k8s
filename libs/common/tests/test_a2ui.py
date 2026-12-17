from common import a2ui


def test_capabilities_round_trip():
    assert a2ui.accepts(a2ui.renderer_capabilities())


def test_no_capabilities_means_no_a2ui():
    assert not a2ui.accepts(None)
    assert not a2ui.accepts({})
    assert not a2ui.accepts({"a2uiRendererCapabilities": {"0.9": {"supportedCatalogIds": [a2ui.BASIC_CATALOG]}}})
    assert not a2ui.accepts(a2ui.renderer_capabilities(("https://example.com/other-catalog.json",)))
    assert not a2ui.accepts({"a2uiRendererCapabilities": {"1.0": "yes"}})
