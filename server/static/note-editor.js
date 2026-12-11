/* AlphaNote 所見即所得編輯器（alphanote.html 閱讀器的「編輯」）
 *
 * 以前編輯是一個大 textarea，要自己寫 Markdown。現在用 Toast UI Editor 的 WYSIWYG 模式：
 * 標題、粗體、清單、表格都用工具列或快捷鍵，存檔時再轉回 Markdown 寫回 Obsidian 的 .md。
 *
 * 兩個保護：
 * 1. frontmatter（--- 之間的 YAML）不進編輯器，另外放在「屬性」欄位原樣保留。
 * 2. 編輯器輸出會整份重新排版（- 變 *、表格補空白…），所以存檔時逐區塊比對：
 *    渲染結果沒變的區塊沿用原文，只有真的改過的區塊才換成編輯器的輸出（mergeMarkdown）。
 *    沒動的筆記存檔 = 位元組完全相同；wikilink、callout、![[內嵌]] 都不會被改寫。
 *
 * 編輯器檔案放在 vendor/toastui/（Toast UI Editor 3.2.2，MIT），第一次按編輯才載入。
 */
(function (global) {
  'use strict';

  const VENDOR = 'vendor/toastui/';
  let loading = null;

  function base() {
    return global.location.pathname.replace(/\/(alphanote|app|console)?\/?$/, '');
  }

  function addCss(href) {
    if (document.querySelector(`link[data-ne="${href}"]`)) return;
    const l = document.createElement('link');
    l.rel = 'stylesheet'; l.href = href; l.dataset.ne = href;
    document.head.appendChild(l);
  }
  function addScript(src) {
    return new Promise((res, rej) => {
      const s = document.createElement('script');
      s.src = src; s.onload = res; s.onerror = () => rej(new Error('載入失敗：' + src));
      document.head.appendChild(s);
    });
  }

  function load() {
    if (loading) return loading;
    const b = base() + '/';
    addCss(b + VENDOR + 'toastui-editor.min.css');
    addCss(b + VENDOR + 'toastui-editor-dark.min.css');
    loading = (async () => {
      if (!global.marked) await addScript(b + 'marked.min.js');
      if (!global.toastui) await addScript(b + VENDOR + 'toastui-editor-all.min.js');
      await addScript(b + VENDOR + 'zh-tw.js');
    })().catch(e => { loading = null; throw e; });
    return loading;
  }

  // ── frontmatter ──
  function splitFrontmatter(md) {
    const m = /^---\r?\n[\s\S]*?\r?\n---\r?\n/.exec(md);
    return m ? { fm: m[0], body: md.slice(m[0].length) } : { fm: '', body: md };
  }

  // ── 逐區塊合併：沒改的區塊用原文 ──
  function mergeMarkdown(orig, edited) {
    const blocks = md => {
      const out = [];
      for (const t of global.marked.lexer(md)) {
        if (t.type === 'space') { if (out.length) out[out.length - 1].sep += t.raw; continue; }
        const raw = t.raw.replace(/\n+$/, '');
        out.push({ t, raw, sep: t.raw.slice(raw.length) });
      }
      return out;
    };
    const html = b => { try { return global.marked.parser([b.t]).replace(/\s+/g, ' ').trim(); } catch (e) { return b.raw; } };
    // 編輯器新寫出來的區塊：清單符號改回 Obsidian 慣用的 -，拿掉 [[ ]] 前多餘的跳脫
    const tidy = s => s.replace(/^(\s*)\* /gm, '$1- ').replace(/\\([\[\]])/g, '$1');
    const A = blocks(orig), B = blocks(edited);
    const ha = A.map(html), hb = B.map(html);
    const n = A.length, m = B.length;
    const dp = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      dp[i][j] = ha[i] === hb[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    const out = []; let i = 0, j = 0, changed = 0, removed = 0;
    while (j < m || i < n) {
      if (i < n && j < m && ha[i] === hb[j]) { out.push({ raw: A[i].raw, sep: A[i].sep, src: i }); i++; j++; }
      else if (i < n && (j >= m || dp[i + 1][j] >= dp[i][j + 1])) { i++; removed++; }
      else { out.push({ raw: tidy(B[j].raw), sep: '\n\n', src: -1 }); j++; changed++; }
    }
    if (!changed && !removed) return { markdown: orig, changed, removed };
    let md = (orig.match(/^\s*/) || [''])[0];   // frontmatter 後的空行 lexer 不會留
    out.forEach((b, k) => {
      const next = out[k + 1];
      md += b.raw + (next ? (b.src >= 0 && next.src === b.src + 1 ? b.sep : '\n\n') : '\n');
    });
    return { markdown: md, changed, removed };
  }

  // ── 編輯器實例 ──
  let editor = null, origBody = '', origFm = '';

  async function open(host, markdown, { onSave, onImage } = {}) {
    await load();
    close();
    const { fm, body } = splitFrontmatter(markdown);
    origBody = body; origFm = fm;
    const dark = document.documentElement.getAttribute('data-theme') === 'dark';
    editor = new global.toastui.Editor({
      el: host,
      initialValue: body,
      initialEditType: 'wysiwyg',
      previewStyle: 'tab',
      height: 'auto',
      minHeight: '60vh',
      language: 'zh-TW',
      theme: dark ? 'dark' : 'light',
      usageStatistics: false,
      autofocus: false,
      toolbarItems: [
        ['heading', 'bold', 'italic', 'strike'],
        ['ul', 'ol', 'task', 'indent', 'outdent'],
        ['quote', 'hr', 'table', 'link'],
        ['code', 'codeblock'],
      ],
      hooks: {
        // 預設會把貼上的圖轉成 base64 塞進 .md，檔案會爆大；圖請在 Obsidian 貼
        addImageBlobHook: () => { if (onImage) onImage(); return false; },
      },
    });
    if (onSave) {
      host.addEventListener('keydown', e => {
        if ((e.metaKey || e.ctrlKey) && e.key === 's') { e.preventDefault(); onSave(); }
      });
    }
    return editor;
  }

  function close() {
    if (editor) { editor.destroy(); editor = null; }
  }

  // 屬性欄只顯示 YAML 本身（不含 --- 兩行）
  const fmInner = fm => fm.replace(/^---\r?\n/, '').replace(/\r?\n---\r?\n$/, '');

  // 組回完整 .md：frontmatter（屬性欄可能改過）＋合併後的內文
  function result(fmText) {
    if (!editor) return null;
    const merged = mergeMarkdown(origBody, editor.getMarkdown());
    let fm = origFm;
    if (fmText != null && fmText !== fmInner(origFm)) {
      fm = fmText.trim() ? '---\n' + fmText.replace(/\s+$/, '') + '\n---\n' : '';
    }
    return { markdown: fm + merged.markdown, dirty: merged.changed + merged.removed > 0 || fm !== origFm };
  }

  function frontmatter() { return fmInner(origFm); }

  global.NoteEditor = { load, open, close, result, frontmatter, mergeMarkdown, splitFrontmatter };
})(window);
