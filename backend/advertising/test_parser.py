"""官方 AdSense 範例與惡意輸入只會產生安全欄位或驗證錯誤。"""

from unittest import TestCase

from django.core.exceptions import ValidationError

from .parser import parse_site_code, parse_unit_code

CLIENT = "ca-pub-1234567890123456"
OTHER_CLIENT = "ca-pub-0000000000000000"
LOADER_URL = f"https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={CLIENT}"
LOADER = f'<script async src="{LOADER_URL}" crossorigin="anonymous"></script>'
META = f'<meta name="google-adsense-account" content="{CLIENT}">'
PUSH = "<script>(adsbygoogle = window.adsbygoogle || []).push({});</script>"
UNIT = f'''<ins class="adsbygoogle"
    style="display:block"
    data-ad-client="{CLIENT}"
    data-ad-slot="0123456789"
    data-ad-format="auto"
    data-full-width-responsive="true"></ins>'''


class SiteCodeParserTests(TestCase):
    def test_blank_code_has_no_publisher(self):
        for code in ("", " \n\t", None):
            with self.subTest(code=code):
                self.assertEqual(parse_site_code(code), "")

    def test_official_loader_extracts_only_the_publisher(self):
        self.assertEqual(parse_site_code(LOADER), CLIENT)

    def test_official_meta_and_self_closing_meta_extract_the_publisher(self):
        for code in (META, META.replace(">", " />")):
            with self.subTest(code=code):
                self.assertEqual(parse_site_code(code), CLIENT)

    def test_attribute_order_quotes_and_html_case_do_not_change_the_publisher(self):
        code = f"<SCRIPT CROSSORIGIN='anonymous' SRC='{LOADER_URL}' ASYNC='async'></SCRIPT>"
        self.assertEqual(parse_site_code(code), CLIENT)
        self.assertEqual(
            parse_site_code(f"<META CONTENT='{CLIENT}' NAME='google-adsense-account'>"), CLIENT
        )

    def test_balanced_html_comments_outside_the_tag_are_ignored(self):
        code = f"<!-- 網站驗證 -->\n{LOADER}\n<!-- 不會輸出的 <script>alert(1)</script> -->"
        self.assertEqual(parse_site_code(code), CLIENT)

    def test_loader_url_must_be_the_exact_official_https_url(self):
        urls = (
            LOADER_URL.replace("https:", "http:"),
            LOADER_URL.replace("https:", ""),
            LOADER_URL.replace("pagead2.googlesyndication.com", "evil.example"),
            LOADER_URL.replace("pagead2.googlesyndication.com", "pagead2.googlesyndication.com.evil.example"),
            LOADER_URL.replace("pagead2.googlesyndication.com", "pagead2.googlesyndication.com@evil.example"),
            LOADER_URL.replace("/pagead/js/", "/pagead/"),
            LOADER_URL.replace("/pagead/js/", "/pagead/js/../js/"),
            LOADER_URL + "&extra=1",
            LOADER_URL + f"&client={OTHER_CLIENT}",
            LOADER_URL + "#fragment",
            LOADER_URL.replace("ca-pub-", "ca%2Dpub%2D"),
            " " + LOADER_URL,
            LOADER_URL.replace("https://", "https://user:secret@"),
            LOADER_URL.replace(".com/", ".com:443/"),
        )
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValidationError):
                parse_site_code(LOADER.replace(LOADER_URL, url))

    def test_loader_requires_only_official_attributes(self):
        codes = (
            LOADER.replace(" async", ""),
            LOADER.replace(" crossorigin=\"anonymous\"", ""),
            LOADER.replace("anonymous", "use-credentials"),
            LOADER.replace(" async", ' async="false"'),
            LOADER.replace(" async", ' async="async" onload="alert(1)"'),
            LOADER.replace(" async", ' async defer'),
            LOADER.replace(" async", ' async type="text/javascript"'),
            LOADER.replace("</script>", "alert(1)</script>"),
            LOADER.replace("</script>", "(adsbygoogle=window.adsbygoogle||[]).push({});</script>"),
        )
        for code in codes:
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_site_code(code)

    def test_duplicate_attributes_are_rejected_case_insensitively(self):
        for code in (
            LOADER.replace(" async", " async ASYNC"),
            LOADER.replace(" src=", f' SRC="{LOADER_URL}" src='),
            META.replace(" name=", ' NAME="google-adsense-account" name='),
            META.replace(" content=", f' CONTENT="{OTHER_CLIENT}" content='),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_site_code(code)

    def test_meta_requires_the_official_name_and_no_extra_attributes(self):
        for code in (
            META.replace("google-adsense-account", "google-adsense-platform-account"),
            META.replace(" name=", ' http-equiv="refresh" name='),
            META.replace(" content=", ' onload="alert(1)" content='),
            META.replace(f' content="{CLIENT}"', ""),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_site_code(code)

    def test_publisher_ids_require_sixteen_ascii_digits(self):
        for client in (
            "pub-1234567890123456", "ca-pub-123", "ca-pub-12345678901234567",
            "ca-pub-１２３４５６７８９０１２３４５６", "ca-pub-123456789012345x", CLIENT + " ",
        ):
            with self.subTest(client=client), self.assertRaises(ValidationError):
                parse_site_code(META.replace(CLIENT, client))

    def test_multiple_or_unrelated_elements_are_rejected(self):
        for code in (
            LOADER + LOADER, META + META, LOADER + META, UNIT + PUSH,
            f"<head>{LOADER}</head>", f"{LOADER}<iframe src='https://evil.example'></iframe>",
            f"{META}<img src=x onerror=alert(1)>", PUSH, "<!-- only a comment -->",
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_site_code(code)

    def test_non_text_code_raises_a_readable_validation_error(self):
        for code in (1, [], {}):
            with self.subTest(code=code), self.assertRaises(ValidationError) as caught:
                parse_site_code(code)
            self.assertIn("請貼上", caught.exception.messages[0])


class UnitCodeParserTests(TestCase):
    def test_blank_code_has_no_unit(self):
        for code in ("", " \n\t", None):
            with self.subTest(code=code):
                self.assertIsNone(parse_unit_code(code))

    def test_official_responsive_unit_returns_only_normalized_fields(self):
        result = parse_unit_code(LOADER + "\n<!-- responsive -->\n" + UNIT + PUSH)
        self.assertEqual(result, {
            "client": CLIENT,
            "ad_slot": "0123456789",
            "attributes": [("data-ad-format", "auto"), ("data-full-width-responsive", "true")],
            "style": "display:block",
        })
        self.assertNotIn("script", str(result))
        self.assertNotIn("<", str(result))

    def test_loader_is_optional_and_can_appear_after_the_unit(self):
        expected = parse_unit_code(UNIT + PUSH)
        self.assertEqual(parse_unit_code(UNIT + LOADER + PUSH), expected)

    def test_official_fixed_size_unit_preserves_dimensions(self):
        code = f'''<ins class="adsbygoogle" style="display:inline-block;width:728px;height:90px"
            data-ad-client="{CLIENT}" data-ad-slot="1234567890"></ins>{PUSH}'''
        result = parse_unit_code(code)
        self.assertEqual(result["style"], "display:inline-block;width:728px;height:90px")
        self.assertEqual(result["attributes"], [])

    def test_css_whitespace_case_and_order_are_canonicalized(self):
        result = parse_unit_code(UNIT.replace("display:block", " HEIGHT: 250PX; WIDTH : 300px; DISPLAY: INLINE-BLOCK; ") + PUSH)
        self.assertEqual(result["style"], "display:inline-block;width:300px;height:250px")

    def test_official_in_article_unit_preserves_safe_alignment_and_layout(self):
        # https://support.google.com/adsense/answer/9189961?hl=en
        code = f'''{LOADER}<ins class="adsbygoogle" style="display:block; text-align:center;"
            data-ad-layout="in-article" data-ad-format="fluid" data-ad-client="{CLIENT}"
            data-ad-slot="5678" data-full-width-responsive="false"></ins>{PUSH}'''
        result = parse_unit_code(code)
        self.assertEqual(result["style"], "display:block;text-align:center")
        self.assertEqual(result["attributes"], [
            ("data-ad-format", "fluid"), ("data-full-width-responsive", "false"),
            ("data-ad-layout", "in-article"),
        ])

    def test_allowed_formats_and_responsive_values_are_preserved(self):
        for ad_format in ("auto", "horizontal", "rectangle", "vertical", "fluid", "autorelaxed"):
            for responsive in ("true", "false"):
                code = UNIT.replace('data-ad-format="auto"', f'data-ad-format="{ad_format}"')
                code = code.replace('data-full-width-responsive="true"', f'data-full-width-responsive="{responsive}"')
                with self.subTest(ad_format=ad_format, responsive=responsive):
                    self.assertIn(("data-ad-format", ad_format), parse_unit_code(code + PUSH)["attributes"])

    def test_in_feed_layout_key_is_preserved(self):
        code = UNIT.replace('data-ad-format="auto"', 'data-ad-format="fluid" data-ad-layout-key="-gw-1+2a-9x+5c"')
        self.assertIn(("data-ad-layout-key", "-gw-1+2a-9x+5c"), parse_unit_code(code + PUSH)["attributes"])

    def test_official_fluid_in_feed_unit_preserves_fixed_height_without_width(self):
        # https://support.google.com/adsense/answer/9189959?hl=en
        code = f'''{LOADER}<ins class="adsbygoogle" style="display:block;height:120px"
            data-ad-format="fluid" data-ad-layout="image-top" data-ad-layout-key="xxxxxxxx"
            data-ad-client="{CLIENT}" data-ad-slot="123456"></ins>{PUSH}'''
        result = parse_unit_code(code)
        self.assertEqual(result["style"], "display:block;height:120px")
        self.assertEqual(result["attributes"], [
            ("data-ad-format", "fluid"), ("data-ad-layout", "image-top"),
            ("data-ad-layout-key", "xxxxxxxx"),
        ])

    def test_non_fluid_units_reject_fixed_height_without_width(self):
        for ad_format in (None, "auto", "horizontal", "rectangle", "vertical", "autorelaxed"):
            code = UNIT.replace("display:block", "display:block;height:120px")
            attribute = f'data-ad-format="{ad_format}"' if ad_format else ""
            code = code.replace('data-ad-format="auto"', attribute)
            with self.subTest(ad_format=ad_format), self.assertRaises(ValidationError):
                parse_unit_code(code + PUSH)

    def test_fluid_units_still_reject_unsafe_dimensions_and_width_without_height(self):
        fluid = UNIT.replace('data-ad-format="auto"', 'data-ad-format="fluid"')
        for style in (
            "display:block;width:300px", "display:block;height:0px", "display:block;height:-120px",
            "display:block;height:120.5px", "display:block;width:100%;height:120px",
            "display:block;height:calc(120px)", "display:block;height:120px;position:fixed",
        ):
            with self.subTest(style=style), self.assertRaises(ValidationError):
                parse_unit_code(fluid.replace("display:block", style) + PUSH)

    def test_minified_or_spaced_official_push_is_accepted(self):
        for push in (
            "(adsbygoogle=window.adsbygoogle||[]).push({});",
            "\n ( adsbygoogle = window.adsbygoogle || [ ] ) . push ( { } ) ;\n",
        ):
            with self.subTest(push=push):
                self.assertEqual(parse_unit_code(UNIT + f"<script>{push}</script>")["client"], CLIENT)

    def test_unit_requires_exactly_one_ins_and_one_push(self):
        for code in (
            UNIT, PUSH, LOADER, UNIT + UNIT + PUSH, UNIT + PUSH + PUSH,
            LOADER + LOADER + UNIT + PUSH, META + UNIT + PUSH,
            UNIT + PUSH.replace("push({});", "push({});(adsbygoogle=window.adsbygoogle||[]).push({});"),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_unit_code(code)

    def test_loader_and_unit_publishers_must_match(self):
        with self.assertRaises(ValidationError) as caught:
            parse_unit_code(LOADER.replace(CLIENT, OTHER_CLIENT) + UNIT + PUSH)
        self.assertIn("必須一致", caught.exception.messages[0])

    def test_required_attributes_and_class_are_validated(self):
        for code in (
            UNIT.replace('class="adsbygoogle"', 'class="adsbygoogle custom"'),
            UNIT.replace('class="adsbygoogle"', 'class="ADSBYGOOGLE"'),
            UNIT.replace('class="adsbygoogle"', "class"),
            UNIT.replace('style="display:block"', ""),
            UNIT.replace(f'data-ad-client="{CLIENT}"', ""),
            UNIT.replace('data-ad-slot="0123456789"', ""),
            UNIT.replace('data-ad-slot="0123456789"', 'data-ad-slot="1e3"'),
            UNIT.replace('data-ad-slot="0123456789"', 'data-ad-slot="１２３"'),
            UNIT.replace('data-ad-slot="0123456789"', 'data-ad-slot=""'),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_unit_code(code + PUSH)

    def test_unknown_or_event_attributes_are_rejected(self):
        for attribute in (
            'onclick="alert(1)"', 'onmouseover="alert(1)"', 'id="unit"', 'title="unit"',
            'data-ad-host="ca-host-pub-1234567890123456"', 'data-extra="value"',
            'data-matched-content-ui-type="image_sidebyside"', 'hidden',
        ):
            with self.subTest(attribute=attribute), self.assertRaises(ValidationError):
                parse_unit_code(UNIT.replace("<ins ", f"<ins {attribute} ") + PUSH)

    def test_duplicate_unit_attributes_and_styles_are_rejected(self):
        for code in (
            UNIT.replace("<ins ", '<ins DATA-AD-SLOT="42" '),
            UNIT.replace("<ins ", '<ins CLASS="adsbygoogle" '),
            UNIT.replace("display:block", "display:block;DISPLAY:inline-block"),
            UNIT.replace("display:block", "display:block;width:300px;width:300px;height:250px"),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                parse_unit_code(code + PUSH)

    def test_unsafe_or_unsupported_css_is_rejected(self):
        styles = (
            "display:none", "position:fixed;display:block", "display:block;background:url(https://evil.example)",
            "display:expression(alert(1))", "display:block!important", "display:block;behavior:url(x)",
            "display:block;--custom:1", "display:block;text-align:left", "display:block;color:red",
            "display:block;width:100%;height:250px", "display:block;width:-300px;height:250px",
            "display:block;width:0px;height:250px", "display:block;width:300.5px;height:250px",
            "display:block;width:calc(300px);height:250px", "display:block;width:300px",
            "display:block;height:250px", "width:300px;height:250px", "display:block;;",
            r"displ\61y:block", "display:block/*comment*/", "display:block;@import 'https://evil.example'",
        )
        for style in styles:
            with self.subTest(style=style), self.assertRaises(ValidationError):
                parse_unit_code(UNIT.replace("display:block", style) + PUSH)

    def test_optional_attribute_values_are_restricted(self):
        for attribute, value in (
            ("data-ad-format", "auto,rectangle"), ("data-ad-format", "unknown"),
            ("data-full-width-responsive", "1"), ("data-full-width-responsive", "TRUE"),
            ("data-ad-layout", "in-article onclick=alert(1)"), ("data-ad-layout", ""),
            ("data-ad-layout-key", "key&#34; onclick=alert(1)"), ("data-ad-layout-key", "<script>"),
            ("data-ad-layout-key", ""), ("data-ad-layout-key", "a" * 201),
        ):
            code = UNIT
            if attribute in {"data-ad-format", "data-full-width-responsive"}:
                old = "auto" if attribute == "data-ad-format" else "true"
                code = code.replace(f'{attribute}="{old}"', f'{attribute}="{value}"')
            else:
                code = code.replace("<ins ", f'<ins {attribute}="{value}" ')
            with self.subTest(attribute=attribute, value=value), self.assertRaises(ValidationError):
                parse_unit_code(code + PUSH)

    def test_arbitrary_javascript_comments_and_nonempty_push_objects_are_rejected(self):
        for script in (
            "alert(1);", "(adsbygoogle=window.adsbygoogle||[]).push({});alert(1);",
            "// comment\n(adsbygoogle=window.adsbygoogle||[]).push({});",
            "/* comment */(adsbygoogle=window.adsbygoogle||[]).push({});",
            "<!-- comment -->\n(adsbygoogle=window.adsbygoogle||[]).push({});",
            "(adsbygoogle=window.adsbygoogle||[]).push({google_ad_client:'x'});",
            "(adsbygoogle=window.adsbygoogle||[]).push({foo:alert(1)});",
            "(adsbygoogle=window.adsbygoogle||[]).push({})", "window.adsbygoogle.push({});",
            "(adsbygoogle=window.adsbygoogle||[]).requestNonPersonalizedAds=1;",
        ):
            with self.subTest(script=script), self.assertRaises(ValidationError):
                parse_unit_code(UNIT + f"<script>{script}</script>")

    def test_push_script_cannot_have_attributes(self):
        for attribute in ('type="text/javascript"', 'nonce="x"', 'onload="alert(1)"', "async"):
            with self.subTest(attribute=attribute), self.assertRaises(ValidationError):
                parse_unit_code(UNIT + PUSH.replace("<script>", f"<script {attribute}>"))


class MarkupIntegrityTests(TestCase):
    def test_unbalanced_or_self_closing_non_void_elements_are_rejected(self):
        for code in (
            LOADER.replace("</script>", ""), LOADER.replace("></script>", " />"),
            UNIT.replace("</ins>", "") + PUSH, UNIT.replace("></ins>", " />") + PUSH,
            UNIT.replace("</ins>", "</script>") + PUSH, UNIT + PUSH + "</ins>",
            META + "</meta>",
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                (parse_unit_code if "<ins" in code else parse_site_code)(code)

    def test_htmlparser_silently_skipped_tokens_are_rejected(self):
        for token in ("</>", "</ >", "<!bad>"):
            for code in (token + META, META + token, UNIT + token + PUSH, UNIT + PUSH + token):
                with self.subTest(code=code), self.assertRaises(ValidationError):
                    (parse_unit_code if "<ins" in code else parse_site_code)(code)

    def test_unbalanced_or_malformed_comments_are_rejected(self):
        for comment in ("<!-- unfinished", "<!-- malformed --!>", "<!-- nested <!-- label -->", "<!-- bad -- label -->"):
            with self.subTest(comment=comment), self.assertRaises(ValidationError):
                parse_site_code(META + comment)

    def test_content_and_comments_inside_ins_are_rejected(self):
        for content in ("unexpected text", "<!-- label -->", "<img src=x onerror=alert(1)>", "<ins></ins>"):
            with self.subTest(content=content), self.assertRaises(ValidationError):
                parse_unit_code(UNIT.replace("</ins>", content + "</ins>") + PUSH)

    def test_stray_text_entities_declarations_and_processing_instructions_are_rejected(self):
        for prefix in ("text", "&nbsp;", "&#32;", "<!DOCTYPE html>", "<?xml version='1.0'?>", "<![CDATA[x]]>"):
            with self.subTest(prefix=prefix), self.assertRaises(ValidationError):
                parse_site_code(prefix + META)

    def test_malformed_opening_and_closing_tag_attributes_are_rejected(self):
        for code in (
            META.replace('" content=', '"content='),
            LOADER.replace("</script>", "</script onload=alert(1)>"),
            UNIT.replace("</ins>", "</ins/>"),
            UNIT.replace('"\n    style=', '"style='),
        ):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                (parse_unit_code if "<ins" in code else parse_site_code)(code + (PUSH if "<ins" in code else ""))

    def test_unit_attribute_entity_decoding_cannot_add_attributes(self):
        code = UNIT.replace('data-ad-format="auto"', 'data-ad-format="auto&#34; onload=&#34;alert(1)"')
        with self.assertRaises(ValidationError):
            parse_unit_code(code + PUSH)
