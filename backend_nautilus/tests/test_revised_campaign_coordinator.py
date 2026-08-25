from backend_nautilus.approval.revised_campaign import candidate_parameter_vector


def test_candidate_parameter_vector_is_component_exact() -> None:
    binding = candidate_parameter_vector(
        parameters={"length": 20}, yaml_sha256="a" * 64,
        semantic_sha256="b" * 64, economics_sha256="c" * 64,
        windows_sha256="d" * 64,
    )

    assert len(binding) == 64
    assert binding != candidate_parameter_vector(
        parameters={"length": 21}, yaml_sha256="a" * 64,
        semantic_sha256="b" * 64, economics_sha256="c" * 64,
        windows_sha256="d" * 64,
    )
