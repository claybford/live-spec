# MIT License
#
# Copyright (c) 2026 Clayton Ford
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Embedding model runtime for a Living Specification.

The byte-level BPE tokenizer and the numpy granite-embedding-small-english-r2
Embedder used by find. Standard library only at import; numpy is supplied by
the caller, so this module must not import lspec_core.
"""

import os
import unicodedata

# Unicode White_Space, which the tokenizer's regex \s matches.
_WS = frozenset("\t\n\x0b\x0c\r \x85\xa0       " "         　")
_CONTRACTIONS = ("'s", "'t", "'re", "'ve", "'m", "'ll", "'d")


def _char_kind(ch):
    """'L' letter, 'N' number, 'S' whitespace, 'P' anything else."""
    if ch in _WS:
        return "S"
    cat = unicodedata.category(ch)[0]
    return cat if cat in "LN" else "P"


def pretokenize(text):
    """The GPT-2 split, scanned by hand (Python's re has no \\p{L}):
    's|'t|'re|'ve|'m|'ll|'d| ?\\p{L}+| ?\\p{N}+| ?[^\\s\\p{L}\\p{N}]+|\\s+(?!\\S)|\\s+
    """
    out, i, n = [], 0, len(text)
    kinds = [_char_kind(c) for c in text]
    while i < n:
        hit = next((c for c in _CONTRACTIONS if text.startswith(c, i)), None)
        if hit:
            out.append(hit)
            i += len(hit)
            continue
        j = i + 1 if text[i] == " " and i + 1 < n and kinds[i + 1] != "S" else i
        if kinds[j] != "S":  # ' ?L+', ' ?N+', ' ?[^\s L N]+'
            k, end = kinds[j], j + 1
            while end < n and kinds[end] == k:
                end += 1
            out.append(text[i:end])
            i = end
            continue
        end = i + 1  # a whitespace run
        while end < n and kinds[end] == "S":
            end += 1
        if end < n and end - i > 1:  # \s+(?!\S): the last one starts the next token
            end -= 1
        out.append(text[i:end])
        i = end
    return out


def _strings(blob, ends):
    """The UTF-8 strings convert.py packed as one byte blob and end offsets."""
    raw, start, out = blob.tobytes(), 0, []
    for end in ends.tolist():
        out.append(raw[start:end].decode("utf-8"))
        start = end
    return out


class BPETokenizer:
    """The model's byte-level BPE (IBM's tokenizer.json, packed into weights.npz by
    convert.py under "tok:"): added tokens matched leftmost-longest (raw-text
    tokens, then NFC text tokens), GPT-2 pre-tokenization, byte-to-unicode,
    merges, [CLS] ... [SEP]. TOK maps each "tok:" name to its numpy array."""

    def __init__(self, tok):
        tokens = _strings(tok["tok:vocab"], tok["tok:vocab_ends"])
        self.vocab = {t: i for i, t in enumerate(tokens)}
        self.ranks = {
            (tokens[a], tokens[b]): r
            for r, (a, b) in enumerate(tok["tok:merges"].tolist())
        }
        added = list(
            zip(
                _strings(tok["tok:added"], tok["tok:added_ends"]),
                tok["tok:added_meta"].tolist(),
            )
        )
        self.passes = [
            {
                content: (tid, bool(lstrip), bool(rstrip))
                for content, (tid, lstrip, rstrip, norm) in added
                if bool(norm) == normalized
            }
            for normalized in (False, True)
        ]
        bs = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
        cs, extra = bs[:], 0
        for b in range(256):
            if b not in bs:  # unprintable bytes map past U+00FF, in order
                bs.append(b)
                cs.append(256 + extra)
                extra += 1
        self.byte_map = dict(zip(bs, map(chr, cs)))
        self.cls, self.sep = self.passes[0]["[CLS]"][0], self.passes[0]["[SEP]"][0]
        self.cache = {}

    @staticmethod
    def _split_pass(text, added):
        out, i, start, n = [], 0, 0, len(text)
        longest = max(map(len, added))
        while i < n:
            match = next(
                (
                    text[i : i + k]
                    for k in range(min(longest, n - i), 0, -1)
                    if text[i : i + k] in added
                ),
                None,
            )
            if match is None:
                i += 1
                continue
            tid, lstrip, rstrip = added[match]
            left, right = i, i + len(match)
            while lstrip and left > start and text[left - 1] in _WS:
                left -= 1
            while rstrip and right < n and text[right] in _WS:
                right += 1
            if left > start:
                out.append((text[start:left], None))
            out.append((match, tid))
            i = start = right
        if start < n:
            out.append((text[start:], None))
        return out

    def _bpe(self, word):
        if word not in self.cache:
            parts = list(word)
            while len(parts) > 1:
                rank, k = min(
                    (self.ranks.get(pair, 1 << 30), k)
                    for k, pair in enumerate(zip(parts, parts[1:]))
                )
                if rank == 1 << 30:
                    break
                a, b = parts[k], parts[k + 1]
                merged, k = [], 0
                while k < len(parts):  # every occurrence of the pair, left to right
                    if k + 1 < len(parts) and parts[k] == a and parts[k + 1] == b:
                        merged.append(a + b)
                        k += 2
                    else:
                        merged.append(parts[k])
                        k += 1
                parts = merged
            self.cache[word] = [self.vocab[p] for p in parts]
        return self.cache[word]

    def encode(self, text):
        pieces = [(text, None)]
        for normalized, added in zip((False, True), self.passes):
            if normalized:  # NFC applies to the text between raw-matched tokens
                pieces = [
                    (unicodedata.normalize("NFC", p) if t is None else p, t)
                    for p, t in pieces
                ]
            pieces = [
                out
                for p, t in pieces
                for out in ([(p, t)] if t is not None else self._split_pass(p, added))
            ]
        ids = [self.cls]
        for piece, tid in pieces:
            if tid is not None:
                ids.append(tid)
                continue
            for word in pretokenize(piece):
                ids.extend(
                    self._bpe("".join(self.byte_map[b] for b in word.encode("utf-8")))
                )
        ids.append(self.sep)
        return ids


class Embedder:
    """granite-embedding-small-english-r2 (ModernBERT) in numpy: embedding and
    LayerNorm; 12 pre-norm layers of rotary attention (global every third layer,
    a 64-token window otherwise) and a GELU-gated MLP; final LayerNorm; the
    [CLS] vector, L2-normalized. Matches IBM's model to cosine 0.9997 (int8)."""

    HEADS, HEAD_DIM, LAYERS, WINDOW = 12, 32, 12, 64
    THETA = {"global": 80000.0, "local": 10000.0}

    def __init__(self, np, folder):
        self.np = np
        f32 = np.float32
        with np.load(os.path.join(folder, "weights.npz"), allow_pickle=False) as z:
            raw = {k: z[k] for k in z.files}
        self.tokenizer = BPETokenizer(raw)
        self.w = {k: v for k, v in raw.items() if ":" not in k}
        for k, v in raw.items():
            if k.startswith("q8:"):
                self.w[k[3:]] = v.astype(f32) * raw["scale:" + k[3:]]
        self.eps, self.scale, self.root_half = (
            f32(1e-5),
            f32(self.HEAD_DIM**-0.5),
            f32(0.5**0.5),
        )
        self.erf = tuple(
            f32(c)
            for c in (
                0.254829592,
                -0.284496736,
                1.421413741,
                -1.453152027,
                1.061405429,
                0.3275911,
            )
        )

    def _norm(self, x, w):
        mu = x.mean(-1, keepdims=True)
        var = ((x - mu) ** 2).mean(-1, keepdims=True)
        return (x - mu) / self.np.sqrt(var + self.eps) * w

    def _gelu(self, x):
        """Exact (erf) GELU in float32; numpy has no erf: Abramowitz & Stegun
        7.1.26 (|error| < 1.5e-7) on |x|, the sign restored by erf's oddness."""
        np, (a1, a2, a3, a4, a5, p), one = self.np, self.erf, self.np.float32(1)
        z = np.abs(x) * self.root_half
        t = one / (one + p * z)
        erf_abs = one - ((((a5 * t + a4) * t + a3) * t + a2) * t + a1) * t * np.exp(
            -z * z
        )
        return np.float32(0.5) * x * (one + np.copysign(erf_abs, x))

    def _rope(self, n, theta):
        np = self.np
        inv = 1.0 / theta ** (
            np.arange(0, self.HEAD_DIM, 2, dtype=np.float32) / self.HEAD_DIM
        )
        f = np.outer(np.arange(n, dtype=np.float32), inv)
        emb = np.concatenate([f, f], -1)
        return np.cos(emb)[:, None, :], np.sin(emb)[:, None, :]

    def _rotate(self, x, cos, sin):
        half = self.HEAD_DIM // 2
        return x * cos + self.np.concatenate([-x[..., half:], x[..., :half]], -1) * sin

    def embed(self, texts):
        """One unit vector per text. Every step but attention works token by
        token, so all texts' tokens run as one matrix; attention runs per text
        (padding texts into stacked groups measured 18% slower)."""
        np, w, H, D = self.np, self.w, self.HEADS, self.HEAD_DIM
        batch = [self.tokenizer.encode(t) for t in texts]
        lengths = [len(ids) for ids in batch]
        starts = np.cumsum([0] + lengths)
        x = self._norm(
            w["embed"][np.concatenate([np.asarray(ids) for ids in batch])],
            w["embed_norm"],
        )
        tables = {k: self._rope(max(lengths), t) for k, t in self.THETA.items()}
        pos = np.arange(max(lengths))
        far = np.abs(pos[:, None] - pos[None, :]) > self.WINDOW
        for l in range(self.LAYERS):
            kind = "global" if l % 3 == 0 else "local"
            h = x if l == 0 else self._norm(x, w[f"{l}.attn_norm"])
            q, k, v = (h @ w[f"{l}.{p}"] for p in "qkv")
            cos, sin = tables[kind]
            out = np.empty_like(q)
            for s, n in zip(starts, lengths):
                qi, ki, vi = (a[s : s + n].reshape(n, H, D) for a in (q, k, v))
                qi, ki = self._rotate(qi, cos[:n], sin[:n]), self._rotate(
                    ki, cos[:n], sin[:n]
                )
                scores = (qi.transpose(1, 0, 2) @ ki.transpose(1, 2, 0)) * self.scale
                if kind == "local":
                    scores = np.where(far[:n, :n], -np.inf, scores)
                scores = np.exp(scores - scores.max(-1, keepdims=True))
                scores /= scores.sum(-1, keepdims=True)
                out[s : s + n] = (
                    (scores @ vi.transpose(1, 0, 2))
                    .transpose(1, 0, 2)
                    .reshape(n, H * D)
                )
            x = x + out @ w[f"{l}.o"]
            h = self._norm(x, w[f"{l}.mlp_norm"])
            x = (
                x
                + (self._gelu(h @ w[f"{l}.gate"]) * (h @ w[f"{l}.up"])) @ w[f"{l}.down"]
            )
        cls = self._norm(x, w["final_norm"])[starts[:-1]]
        return cls / np.linalg.norm(cls, axis=1, keepdims=True)
