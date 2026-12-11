# Reviewed 攴 cuts in Sealie

The [review catalogue](../src/han_decompose/sealie/pu_review.json) records 222 candidate occurrences at stroke level. The 204 selected masks include nine instances of Sealie’s shared 攴 template. Nine candidates have a different seal-script analysis and nine have an uncertain identity or boundary.

| Catalogue field | Interpretation |
| --- | --- |
| Entry key | Hexadecimal code point in Sealie |
| `path`, `ids` | Zero-based child positions and the complete IDS expression at each split from the root |
| `geometry` | SHA-256 of the ordered parsed centerlines. Each stroke starts with its four-byte little-endian point count, followed by its little-endian float32 coordinate pairs. |
| `strokes` | Zero-based indices into the source glyph’s SVG paths, or null for a withheld cut |
| `decision`, `note`, `sources` | Reason for withholding a cut or references for a reading that requires comparison with a historical source |

The geometric reference is the [Sealie source drawing and component manifest](https://github.com/iebb/sealie/tree/d0ebbc14bfa938e372f001ba847e994dbb1589cd). Modern character correspondences follow the Unicode Consortium’s *SealSources-18.0.0* (June 3, 2026), and the IDS input follows Andrew West’s [BabelStone IDS](https://www.babelstone.co.uk/CJK/IDS.TXT) (June 27, 2025).

Historical references are attached to the individual records. They include the Chen Changzhi printing of Xu Shen’s *Shuowen Jiezi*, Duan Yucai’s commentary, and the Taiwan Ministry of Education’s *Dictionary of Chinese Character Variants* (2024). Its entries for [致](https://dict.variants.moe.edu.tw/dictView.jsp?ID=36731) and [敢](https://dict.variants.moe.edu.tw/dictView.jsp?ID=18784) explain the two families excluded here.
