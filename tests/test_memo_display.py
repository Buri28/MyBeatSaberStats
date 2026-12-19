from mybeatsaberstats.playlist.memo_markup import Markup, display_text


def test_visible_memo():
    for source in ("重要", "<b>重要</b>", "<color=red>重要</color>",
                   "<b><i><s><u><size=125%><mark=#ffeebb44>重要</mark></size></u></s></i></b>"):
        assert display_text(source) == "重要"
        assert Markup(source).source == source
    assert display_text("<noparse><br><b></noparse><br>A😀ｱ") == "<br><b>\nA😀ｱ"
    for bad in ("<color=bad>", "<size=x>", "<unknown>", "<b"):
        assert display_text(bad) == bad
    assert display_text('<i angle=15><scale=1.5><mark=#11223344 padding="1,2,3,4">重要</mark></scale></i>') == "重要"
    assert display_text("<link=a\nb>") == "<link=a\nb>"
    for n in (39, 40, 41):
        assert display_text("<color=red>" + "本"*n + "</color>") == "本"*n


def test_tooltip_html():
    from mybeatsaberstats.playlist.memo_markup import display_html, solid_color
    memo = ("<u>Normal⭐4.71→⭐6.41</u><br><i>Hard⭐5.00→⭐<color=#55aaff>8.28</color></i><br>"
            "<s>Expert⭐7.00</s><br><mark=#ffb40060>Expert+⭐9.00<br></mark>")
    out = display_html(memo)
    for tag in ("&lt;", "&gt;", "<br>Expert", "<mark", "<color", "</mark>", "</color>"):
        assert tag not in out
    assert out.count("<br>") == 4
    assert "<u>Normal⭐4.71→⭐6.41</u><br>" in out
    assert '<span style="color:#55aaff;"><i>8.28</i></span>' in out
    assert "<s>Expert⭐7.00</s>" in out
    assert f'background-color:{solid_color("#ffb40060")}' in out
    assert solid_color("#ffb40060") == "#ffe39f"
    # MapMemo のツールチップ（ゲームの HoverHint）と同じ白い背景・黒い文字
    assert 'bgcolor="#ffffff"' in out and "color:#000000" in out
    assert solid_color("red") == "#ff0000"
    # 本文の < や & はエスケープし、解釈できないタグは文字のまま出す
    out = display_html("a<b & <unknown> <noparse><b>x</b></noparse>\n<size=200%>L</size>")
    assert "a&lt;b &amp; &lt;unknown&gt; &lt;b&gt;x&lt;/b&gt;<br>" in out
    assert "font-size:18.0pt" in out
    assert "<script>" not in display_html("<script>")


def test_tooltip_html_nested_colors():
    from mybeatsaberstats.playlist.memo_markup import display_html, solid_color, tmp_color
    assert tmp_color("Green") == "#00ff00" and tmp_color("#123456") == "#123456"
    out = display_html("<mark=blue><color=#00ff0080>x</color></mark>")
    assert f"color:{solid_color('#00ff0080', '#0000ff')}" in out and "background-color:#0000ff" in out
    assert "font-size:24.0pt" in display_html("<size=200%>x</size>", 12)
