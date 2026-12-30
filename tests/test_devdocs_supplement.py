"""The DevDocs supplement corpus: licence proof and per-page identity.

This test reads **only the committed corpus files** under
``benchmarks/fixture-devdocs/corpus/``.  It needs no upstream payload: each
page's body hash is pinned below, so CI can prove that the committed bodies are
exactly what the generator emitted from CodeRAG-Bench's ``library_docs.json``.

``benchmarks/fixture-devdocs/LICENCE`` says the modification to each page is
exactly one prepended ``## <doc_id>`` heading.  These tests are that claim's
enforcement.

Pinned against CodeRAG-Bench ``library_docs.json``
sha256 ``340a9d88eef54ce96050633194e90994162ccf0204783586cef8cfe09761f1e9``
(62,105,800 B), read 2026-12-30.  Regenerating from a different payload must
change these hashes on purpose, in the same commit as the new corpus.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from guaipeca.chunking import chunk_file

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "benchmarks" / "fixture-devdocs" / "corpus"

# (filename, doc_id, sha256 of the *body* — the page minus the heading and its
# trailing blank line).  Exactly 100 pages, in filename order.
PAGES: list[tuple[str, str, str]] = [
    ("flask-Blueprint-add_app_template_global().md", "flask.api.index#flask.Blueprint.add_app_template_global", "1305feb200c26d012e84e75b805b51ec646747a8dd4a6e2b3ce3dcbc5914fc21"),
    ("flask-Blueprint-after_request().md", "flask.api.index#flask.Blueprint.after_request", "2cd09f5ef7e8bd6442b9c3e3d24083c25acf3c2f1b598aeab35e5ee42f651377"),
    ("flask-Blueprint-after_request_funcs().md", "flask.api.index#flask.Blueprint.after_request_funcs", "857d01b61fa92776d6465b8e77b3d283b26ef6203e1813f445d3b06b478a0685"),
    ("flask-Blueprint-before_request().md", "flask.api.index#flask.Blueprint.before_request", "f47ddd8588d478c809aa9d52dc2cf73ce515be6e55550f27744f5c4447da15a4"),
    ("flask-Blueprint-before_request_funcs().md", "flask.api.index#flask.Blueprint.before_request_funcs", "d5d169cbb9c8db915e92cc1fbe9ffd017d4094cea934d32fe4bcd72f5ff1ae53"),
    ("flask-Blueprint-class.md", "flask.api.index#flask.Blueprint", "75bcbcdaa30eae4330171c12c1428b69cdac14cbd0064bd4c497f6bbb992d21a"),
    ("flask-Blueprint-error_handler_spec().md", "flask.api.index#flask.Blueprint.error_handler_spec", "a3d5132ec5caaddf0f57e20a1e96883b0068eeabc565b4c3e725bf3385c890d5"),
    ("flask-Blueprint-errorhandler().md", "flask.api.index#flask.Blueprint.errorhandler", "303c4958e46ea0486fc7874b4ad2b1221d783dde0f6d406df235ed3c475f7078"),
    ("flask-Blueprint-get_send_file_max_age().md", "flask.api.index#flask.Blueprint.get_send_file_max_age", "e5b25541a12e9fb1adfc415cbdb0e0e0c3b6ae9a3143a2a5ea8583441680dc50"),
    ("flask-Blueprint-open_resource().md", "flask.api.index#flask.Blueprint.open_resource", "0251f807f0c117407f3fcb55a2e493c1b8c6671e0e7c71bf9be5c4de3bdc470c"),
    ("flask-Blueprint-register().md", "flask.api.index#flask.Blueprint.register", "38eb6a4650489d01eb5d9eb3dded7b488ba906ff3eef6af4617c0abf88c76f88"),
    ("flask-Blueprint-register_error_handler().md", "flask.api.index#flask.Blueprint.register_error_handler", "f6ce7e3d3ac70732cb7de389f25d69692055297fc6beffa1be4335999f43a8e9"),
    ("flask-Blueprint-route().md", "flask.api.index#flask.Blueprint.route", "7236b6859f6716f5bd70580b4a9515053d94013e8aa8a96f40da7d43a6507802"),
    ("flask-Blueprint-teardown_request().md", "flask.api.index#flask.Blueprint.teardown_request", "d644b0d69703eac6d6a4d83164eb374939fcc0e7022172b646f03ebbd83a6b25"),
    ("flask-Blueprint-teardown_request_funcs().md", "flask.api.index#flask.Blueprint.teardown_request_funcs", "5698659f498de8079f5048a05c444bce150e936d73355ffcbb9c147779e72d10"),
    ("flask-Blueprint-template_context_processors().md", "flask.api.index#flask.Blueprint.template_context_processors", "ad5a4a8db991550a7547c02336f8c88c2413fdf2827a2eed6b865cc3e9942587"),
    ("flask-Blueprint-url_default_functions().md", "flask.api.index#flask.Blueprint.url_default_functions", "cf5403e0a3263d9fcfed7fcf427f33423efb2897c0364dcfe7ed8d1a0bc10c83"),
    ("flask-Blueprint-url_value_preprocessor().md", "flask.api.index#flask.Blueprint.url_value_preprocessor", "9a6a8daab7ef3d811d223f0aed55348b34bae644da8876dd5208d5ae765814ce"),
    ("flask-Blueprint-url_value_preprocessors().md", "flask.api.index#flask.Blueprint.url_value_preprocessors", "4932ab5f3bcb14adb05a3b4fa44f97753316f5d0e76539df0363a326c0aa9d73"),
    ("flask-Config-class.md", "flask.api.index#flask.Config", "6a5f0e1d0301c0875a5e45ce995ec077f438d6e30b0abe7c071dad355daf2c9c"),
    ("flask-Config-from_envvar().md", "flask.api.index#flask.Config.from_envvar", "fc90b1a028e668efe56ce5480f8f1f9ed37fed33c81d26c8d9543154e5689c6c"),
    ("flask-Config-from_file().md", "flask.api.index#flask.Config.from_file", "27446b859a50ae851868fbda588b0f41ee9bc9aaeb9cd13cd2e9d5a4c45e49e5"),
    ("flask-Config-from_object().md", "flask.api.index#flask.Config.from_object", "a681ecd7e8d479defc6bd5e22d0ebf6f50fcdf1d9a9352131d32604f1cde70bb"),
    ("flask-Config-from_pyfile().md", "flask.api.index#flask.Config.from_pyfile", "a87b7230ae7b893f2c975b8b03d09cf68f627d5b5e724ad9f187ebeb87974ba8"),
    ("flask-Config-get_namespace().md", "flask.api.index#flask.Config.get_namespace", "bec1779f783a19daeeb96aa720252447122c1630786c17dc0af1b660d514fe41"),
    ("flask-Flask-add_url_rule().md", "flask.api.index#flask.Flask.add_url_rule", "241c3b580636c6a086b7829de6325d72c718a7308bb51cd20941cc3a866307d7"),
    ("flask-Flask-after_request().md", "flask.api.index#flask.Flask.after_request", "2cd09f5ef7e8bd6442b9c3e3d24083c25acf3c2f1b598aeab35e5ee42f651377"),
    ("flask-Flask-after_request_funcs().md", "flask.api.index#flask.Flask.after_request_funcs", "857d01b61fa92776d6465b8e77b3d283b26ef6203e1813f445d3b06b478a0685"),
    ("flask-Flask-app_context().md", "flask.api.index#flask.Flask.app_context", "736f2b28a2fc32ec1b4b8dbcf28848bd22b713076531337b60bb321160430bb8"),
    ("flask-Flask-before_request().md", "flask.api.index#flask.Flask.before_request", "f47ddd8588d478c809aa9d52dc2cf73ce515be6e55550f27744f5c4447da15a4"),
    ("flask-Flask-before_request_funcs().md", "flask.api.index#flask.Flask.before_request_funcs", "d5d169cbb9c8db915e92cc1fbe9ffd017d4094cea934d32fe4bcd72f5ff1ae53"),
    ("flask-Flask-class.md", "flask.api.index#flask.Flask", "510cb7cc89dcd3eaf121c19a71e3a8b1c2ddcf241802839fb3e706d2fe146146"),
    ("flask-Flask-create_global_jinja_loader().md", "flask.api.index#flask.Flask.create_global_jinja_loader", "23e1a1d6c688a3eec18cf96f8fb57f39ae9c0992dae7af95066eb3b58486b5fb"),
    ("flask-Flask-create_jinja_environment().md", "flask.api.index#flask.Flask.create_jinja_environment", "45ccf32d3d6b5c2907d13aaa4d388bca640dc621e9d02b7c0ea61092d69a1dcc"),
    ("flask-Flask-create_url_adapter().md", "flask.api.index#flask.Flask.create_url_adapter", "e82638de303657bc2c237903ce5ff567d2935598f3726aff2fc06793ea3b213c"),
    ("flask-Flask-default_config().md", "flask.api.index#flask.Flask.default_config", "e69307f5a09e58e8377f2f42ed03f0a0e0e828d7fb40b95c92766aedf74b8e0b"),
    ("flask-Flask-dispatch_request().md", "flask.api.index#flask.Flask.dispatch_request", "17af3f9232f8007b39defec10c945bb10949276e6ee459ba05bbd3f388bf7bbe"),
    ("flask-Flask-do_teardown_appcontext().md", "flask.api.index#flask.Flask.do_teardown_appcontext", "a17efb1f75095a0f921ca482b2c28a5aa5f82caa83c70bf409f9fa0c35ad9771"),
    ("flask-Flask-do_teardown_request().md", "flask.api.index#flask.Flask.do_teardown_request", "99f57a876ca92651787ddbbc79a1fb0f83c409cd5ea7afd1751bfff93b0e2338"),
    ("flask-Flask-error_handler_spec().md", "flask.api.index#flask.Flask.error_handler_spec", "a3d5132ec5caaddf0f57e20a1e96883b0068eeabc565b4c3e725bf3385c890d5"),
    ("flask-Flask-errorhandler().md", "flask.api.index#flask.Flask.errorhandler", "303c4958e46ea0486fc7874b4ad2b1221d783dde0f6d406df235ed3c475f7078"),
    ("flask-Flask-get_send_file_max_age().md", "flask.api.index#flask.Flask.get_send_file_max_age", "e5b25541a12e9fb1adfc415cbdb0e0e0c3b6ae9a3143a2a5ea8583441680dc50"),
    ("flask-Flask-handle_exception().md", "flask.api.index#flask.Flask.handle_exception", "a101cc311d46034ba67618c74b0eeee6209af6816363eec99d1177edb03dcf16"),
    ("flask-Flask-handle_http_exception().md", "flask.api.index#flask.Flask.handle_http_exception", "7849ae554a186e3768b32e1d655706201aa8a1954df801935109ced9e447f6a3"),
    ("flask-Flask-handle_user_exception().md", "flask.api.index#flask.Flask.handle_user_exception", "d48b26905ce0841a84859c5d6db3f3a0d557b432977ba7790b42aeda317a79c0"),
    ("flask-Flask-make_config().md", "flask.api.index#flask.Flask.make_config", "7b9195005c1fed9fb9a6b695b353a8a26ff283727303e41ccdaba0f5ef3b555b"),
    ("flask-Flask-make_response().md", "flask.api.index#flask.Flask.make_response", "c604afa4f4bb88cfba87650fdb513ae0bbd8d976a98ea17cb49d5596863ed00a"),
    ("flask-Flask-open_instance_resource().md", "flask.api.index#flask.Flask.open_instance_resource", "96f7d6f35fb0da3c9ed1a22ee1f474ac460b09d5b60d4f1a90677991da5c7ebc"),
    ("flask-Flask-open_resource().md", "flask.api.index#flask.Flask.open_resource", "0251f807f0c117407f3fcb55a2e493c1b8c6671e0e7c71bf9be5c4de3bdc470c"),
    ("flask-Flask-preprocess_request().md", "flask.api.index#flask.Flask.preprocess_request", "361978e71ca727afbc322310e222d9bf0ee31cba866734d295a986eaec562cca"),
    ("flask-Flask-process_response().md", "flask.api.index#flask.Flask.process_response", "9220a8640cc6e1ae454a686396b021da0443da1535fbf0bfedd8029ce0915498"),
    ("flask-Flask-register_blueprint().md", "flask.api.index#flask.Flask.register_blueprint", "291a445536da991532fd7bd4dbed4bdfd496d5b971220b062ae4077003ef37a8"),
    ("flask-Flask-register_error_handler().md", "flask.api.index#flask.Flask.register_error_handler", "f6ce7e3d3ac70732cb7de389f25d69692055297fc6beffa1be4335999f43a8e9"),
    ("flask-Flask-request_context().md", "flask.api.index#flask.Flask.request_context", "dd5188ae533e203ce21eadddeb1b162e8c6eaa5d1805ede612985e774e817fad"),
    ("flask-Flask-route().md", "flask.api.index#flask.Flask.route", "7236b6859f6716f5bd70580b4a9515053d94013e8aa8a96f40da7d43a6507802"),
    ("flask-Flask-run().md", "flask.api.index#flask.Flask.run", "b34779e3a8ffd76ce0d58ff6e275a0d9c6432dd1d7fbcab4453badff0b2000ec"),
    ("flask-Flask-teardown_appcontext().md", "flask.api.index#flask.Flask.teardown_appcontext", "b1fa6a2b0f48ac599f4c7dddee264e7fbcd4e20b63cdaec84c2db9cf02bf194a"),
    ("flask-Flask-teardown_request().md", "flask.api.index#flask.Flask.teardown_request", "d644b0d69703eac6d6a4d83164eb374939fcc0e7022172b646f03ebbd83a6b25"),
    ("flask-Flask-teardown_request_funcs().md", "flask.api.index#flask.Flask.teardown_request_funcs", "5698659f498de8079f5048a05c444bce150e936d73355ffcbb9c147779e72d10"),
    ("flask-Flask-template_context_processors().md", "flask.api.index#flask.Flask.template_context_processors", "ad5a4a8db991550a7547c02336f8c88c2413fdf2827a2eed6b865cc3e9942587"),
    ("flask-Flask-template_global().md", "flask.api.index#flask.Flask.template_global", "71544baae0ef7f97d27a769936dfa596dbc11f43cfc319b49b70b2359f47afc3"),
    ("flask-Flask-template_test().md", "flask.api.index#flask.Flask.template_test", "f8a5035ddc33ac86f5c5a26b6794765e7ba7ffc5525982dfc71a76f7774e287d"),
    ("flask-Flask-test_client().md", "flask.api.index#flask.Flask.test_client", "4732eaaf2400f3c308affea74b0986250b17ba0774ce13ad5001e77fc144fa23"),
    ("flask-Flask-test_request_context().md", "flask.api.index#flask.Flask.test_request_context", "c58bfbb02387803841b189067d00c0f8fd3bc3f441c7f19a845bac09bb1aef33"),
    ("flask-Flask-testing().md", "flask.api.index#flask.Flask.testing", "191dc2177da47bd79f8ca763fbe95bd37717e81f9bcc7a8807117fe35bb707c3"),
    ("flask-Flask-trap_http_exception().md", "flask.api.index#flask.Flask.trap_http_exception", "38d4f4a04c9340f02406232f7af7ec38e49e4377dcced95a90972c15f4902502"),
    ("flask-Flask-update_template_context().md", "flask.api.index#flask.Flask.update_template_context", "c7d45b22e1ca7467c5aa6918fdc65aefa3197796ad0e0467e841fbcc226efad5"),
    ("flask-Flask-url_default_functions().md", "flask.api.index#flask.Flask.url_default_functions", "cf5403e0a3263d9fcfed7fcf427f33423efb2897c0364dcfe7ed8d1a0bc10c83"),
    ("flask-Flask-url_map().md", "flask.api.index#flask.Flask.url_map", "cdec270b3d611e238e857ed5580644745501b2e3fb2052423f90bb756e6b24f2"),
    ("flask-Flask-url_value_preprocessor().md", "flask.api.index#flask.Flask.url_value_preprocessor", "9a6a8daab7ef3d811d223f0aed55348b34bae644da8876dd5208d5ae765814ce"),
    ("flask-Flask-url_value_preprocessors().md", "flask.api.index#flask.Flask.url_value_preprocessors", "4932ab5f3bcb14adb05a3b4fa44f97753316f5d0e76539df0363a326c0aa9d73"),
    ("flask-Flask-wsgi_app().md", "flask.api.index#flask.Flask.wsgi_app", "723e730ac74d2b36a50641f4560307dfa1f4ab3d299add3052bfbb604154b253"),
    ("flask-Markup-class.md", "flask.api.index#flask.Markup", "40b0ff723b45f47e6f3c43223ff0621a6cd159e523dd35d7cffb85ea7027438a"),
    ("flask-Request-application().md", "flask.api.index#flask.Request.application", "6ad146f5a30226e82aee1cdb53a6eaf15ab707c60669ed2347784c81e5274b21"),
    ("flask-Request-class.md", "flask.api.index#flask.Request", "06603ddf1e2f40c5da5c8637f6a9175cc6ca16eb59abe9b73adbe9299ee1c2e8"),
    ("flask-Request-from_values().md", "flask.api.index#flask.Request.from_values", "6d97b62d6410a8964e44f84dc81799eb35cbd72743e65a64ea86e4d650fe1523"),
    ("flask-Request-get_data().md", "flask.api.index#flask.Request.get_data", "c20d6ada82c3628e985bc1467704f5f8a3717d1cb5cb88ba4303ffe6a75cbf11"),
    ("flask-Request-get_json().md", "flask.api.index#flask.Request.get_json", "16ea157010283587b7b906b241ea01b123cadedffbb8cfda8e25b12d41f24bc3"),
    ("flask-Request-url_rule().md", "flask.api.index#flask.Request.url_rule", "5282d2e229f1b40dbe4d35419027640bf197a6f95fb61a4fcb42a988559c7632"),
    ("flask-Response-class.md", "flask.api.index#flask.Response", "fb46da4369c2a771e699cb02a25c581ea7b171cecf491ae6fa94dbcce11b6ddc"),
    ("flask-Response-delete_cookie().md", "flask.api.index#flask.Response.delete_cookie", "c35ad8d10fb21873e13fc54e480995cd2785b31f1e288067fa05db54f3402c1e"),
    ("flask-Response-force_type().md", "flask.api.index#flask.Response.force_type", "a2da692ce47e06b6eee44cd30198f3d190fe6ad647978af779806eeeadee7c74"),
    ("flask-Response-freeze().md", "flask.api.index#flask.Response.freeze", "3bb1edd45b1f7bbb10706b0775bcfb10fe77cce38d4aa632c2e836272f5c4edc"),
    ("flask-Response-from_app().md", "flask.api.index#flask.Response.from_app", "5f27fde4ce3ecb7a48d1fe921c1672b4898039825bb8f772685f835b9bc67567"),
    ("flask-Response-get_app_iter().md", "flask.api.index#flask.Response.get_app_iter", "d254c4669c0f03d85dfa7baa7d06ba3b43a2a093cb9dcfb6cddd598eb7ed9834"),
    ("flask-Response-get_data().md", "flask.api.index#flask.Response.get_data", "5fb54beebb68179357cf2584014afd8bf09922a6db45934c09fd1ba66b9b45e7"),
    ("flask-Response-get_json().md", "flask.api.index#flask.Response.get_json", "7d23d0a453a586d0178f36470ec1407544f6ae09d8e872d98b56adc0f1077616"),
    ("flask-Response-get_wsgi_headers().md", "flask.api.index#flask.Response.get_wsgi_headers", "1d0e521952540392122d6f9c9ca6aa9235cecc016bb9de9618f9ef92242cc854"),
    ("flask-Response-get_wsgi_response().md", "flask.api.index#flask.Response.get_wsgi_response", "616d04cb5231be03779cd5c19e8b931fa7ff1651707cca7e6ddb80ecdb4fce1a"),
    ("flask-Response-make_conditional().md", "flask.api.index#flask.Response.make_conditional", "3aafc2f5e4759611d189c7a02ff38527bea63cd86a5ed8759e4eea62a4cf6408"),
    ("flask-Response-set_cookie().md", "flask.api.index#flask.Response.set_cookie", "3cc2aa5fafc7d982dad46b330c86ba6c4601acf19f7448195ff8b9c4532e7e92"),
    ("flask-_request_ctx_stack-class.md", "flask.api.index#flask._request_ctx_stack", "da4153166199aa66e2d897730de44b6cc9f5d0f09d29648bd7c2ab676d7c1247"),
    ("flask-abort-class.md", "flask.api.index#flask.abort", "abce5b6b0dff5542db1bc24effc0ccf4ecec625f6b6a128766d96827881bf966"),
    ("flask-after_this_request-class.md", "flask.api.index#flask.after_this_request", "25ab45d186e3df1a95d2ffdc19416031b74e95888f22ca903dcd7d52086203e6"),
    ("flask-appcontext_pushed-class.md", "flask.api.index#flask.appcontext_pushed", "2da0912304e112855f3f3f2f6f91115b7d553cc48b3747d9495196a4c5c35049"),
    ("flask-appcontext_tearing_down-class.md", "flask.api.index#flask.appcontext_tearing_down", "7e8ad8d3ffe3be2d153cce3f6b916caff9130963f812c70a17f095ed52cb7448"),
    ("flask-blueprints-BlueprintSetupState-class.md", "flask.api.index#flask.blueprints.BlueprintSetupState", "ff458dbbdf14d6f7c0ac52d6763c7b3e2c3a95b8fac488223fb47bf320a21cc7"),
    ("flask-cli-AppGroup-class.md", "flask.api.index#flask.cli.AppGroup", "d4c99b22cc63e6d3c9735500564ae7759a41357d7a6e17214b0f1d0179a81a32"),
    ("flask-cli-FlaskGroup-class.md", "flask.api.index#flask.cli.FlaskGroup", "677701ad76fa734f636d31bd63bbf2343464df2e44db27aa790ee73ae1e4908a"),
    ("flask-cli-FlaskGroup-main().md", "flask.api.index#flask.cli.FlaskGroup.main", "de9cbbbd8da2e801d9c1d25aac23984f911b47b47226165e3477f6a460cf8f61"),
]


def _split_page(data: bytes) -> tuple[str, bytes]:
    """Return (doc_id, body) for a committed page.

    The generator writes ``## <doc_id>\\n\\n<body>`` with the body untouched, so
    the split is exact: everything after the first blank line is the body.
    """
    heading, sep, body = data.partition(b"\n\n")
    assert sep, "page has no blank line after the heading"
    assert heading.startswith(b"## "), heading
    return heading[3:].decode("utf-8"), body


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_pinned_page_table_is_complete():
    """100 pages pinned, unique filenames and unique doc_ids."""
    assert len(PAGES) == 100
    assert len({p[0] for p in PAGES}) == 100
    assert len({p[1] for p in PAGES}) == 100


def test_corpus_holds_exactly_the_pinned_pages():
    """No page added, removed, or renamed without changing the pin."""
    on_disk = sorted(p.name for p in CORPUS.iterdir() if p.suffix == ".md")
    assert on_disk == sorted(p[0] for p in PAGES)


@pytest.mark.parametrize("filename,doc_id,body_sha256", PAGES, ids=[p[0] for p in PAGES])
def test_body_is_byte_identical_to_the_intermediate(filename, doc_id, body_sha256):
    """The licence proof: body bytes equal the pinned upstream body bytes."""
    doc, body = _split_page((CORPUS / filename).read_bytes())
    assert doc == doc_id
    assert _sha256(body) == body_sha256


def test_each_page_has_exactly_one_section_headed_by_its_doc_id():
    """One section per page, heading == doc_id, for every chunk.

    This is the invariant the level-1 chunker rule exists to keep: a column-0
    ``#`` comment inside the flattened body must not open a phantom section.
    An empty or comment-derived heading fails here, so the check cannot pass on
    a malformed corpus (`plan-devdocs.md` T2 gate, corrected per adjudication
    IF-2).
    """
    for filename, doc_id, _ in PAGES:
        text = (CORPUS / filename).read_text(encoding="utf-8")
        chunks = chunk_file(filename, text, max_size=2000, split_on_headings=True)
        assert chunks, filename
        assert {c.heading for c in chunks} == {doc_id}, filename
        assert {c.section_id for c in chunks} == {_expected_section_id(filename, doc_id)}, filename


def _expected_section_id(filename: str, doc_id: str) -> str:
    """Section id the chunker derives from a single ``## <doc_id>`` heading.

    Uses ``chunking._make_section_id`` so this test cannot drift from the
    implementation; the path is the corpus filename because the section id is
    path-derived.
    """
    from guaipeca.chunking import _make_section_id

    return _make_section_id(filename, [doc_id])


def test_every_chunk_carries_its_doc_id_as_heading():
    """Whole-corpus count: 100 sections for 100 pages, zero comment headings."""
    section_ids = set()
    for filename, doc_id, _ in PAGES:
        text = (CORPUS / filename).read_text(encoding="utf-8")
        for chunk in chunk_file(filename, text, max_size=2000, split_on_headings=True):
            section_ids.add(chunk.section_id)
            assert not chunk.heading.startswith("#"), (filename, chunk.heading)
    assert len(section_ids) == 100


def test_notice_files_sit_beside_the_corpus():
    """`README.md`/`LICENCE` must not be indexed as pseudo-pages."""
    assert (CORPUS.parent / "LICENCE").is_file()
    assert (CORPUS.parent / "README.md").is_file()
    assert not (CORPUS / "README.md").exists()
    assert not (CORPUS / "LICENCE").exists()


def test_corpus_contains_no_markdown_fences():
    """Bodies are the intermediate's flattened text: no fences, as upstream sent them.

    Recorded because it is the fact the LICENCE wording rests on — the
    intermediate is normalised, and this corpus adds nothing back.
    """
    for path in CORPUS.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?m)^\s*(```|~~~)", text), path.name
