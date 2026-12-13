"""Shared test collaborators for generator integration probes."""


def configure_prompt_builder_stub(builder):
    """Provide the diversity interface of a builder with no semantic catalog."""
    builder._get_allowed_catalog = getattr(builder, '_get_allowed_catalog', lambda: {})
    builder._semantic_lookup = None
    builder.select_catalog = lambda *args: None
    builder.select_niche = lambda *args: ''
    builder.current_catalog_exposure = []
    builder.current_catalog_coverage = {}
    builder.current_catalog_version = None
    builder.current_niche_universe_size = 0
    builder.current_niche = None
    builder.current_niche_coverage = {}
    return builder
