/* AlphaNote 共用主題 —— 控制台（/console）與消費者版（/app）共用同一份偏好。
 *
 * 三種狀態：light（預設）/ dark / system。存在 localStorage 的同一個 key，
 * 所以在任一邊切換，另一邊下次開啟就是同樣的主題。
 *
 * 實際套用的是 <html data-theme="light|dark">，兩邊的 CSS 都只看這個屬性，
 * 不看 prefers-color-scheme —— 使用者的選擇要能蓋過系統設定。
 * system 模式才回頭去問系統，並跟著系統即時切換。
 *
 * 注意：避免閃白，每個頁面的 <head> 會先 inline 一小段同樣邏輯搶在繪製前套用；
 * 這支檔案負責的是切換 UI 與後續同步。
 */
(function (global) {
  const KEY = 'alphanote.theme';
  const VALID = ['light', 'dark', 'system'];
  const mq = global.matchMedia ? global.matchMedia('(prefers-color-scheme: dark)') : null;

  function read() {
    try {
      const v = localStorage.getItem(KEY);
      return VALID.includes(v) ? v : 'light';   // 預設亮色
    } catch { return 'light'; }
  }

  function resolve(pref) {
    if (pref === 'system') return mq && mq.matches ? 'dark' : 'light';
    return pref;
  }

  function apply(pref) {
    const actual = resolve(pref);
    document.documentElement.setAttribute('data-theme', actual);
    document.documentElement.style.colorScheme = actual;
    const meta = document.querySelector('meta[name="theme-color"]:not([media])');
    if (meta) meta.setAttribute('content', actual === 'dark' ? '#12110f' : '#ffffff');
    return actual;
  }

  const Theme = {
    KEY,
    get: read,
    resolved: () => resolve(read()),
    set(pref) {
      if (!VALID.includes(pref)) pref = 'light';
      try { localStorage.setItem(KEY, pref); } catch {}
      apply(pref);
      global.dispatchEvent(new CustomEvent('alphanote:theme', { detail: { pref, actual: resolve(pref) } }));
      return pref;
    },
    // 亮 → 暗 → 跟隨系統 → 亮
    cycle() {
      const order = ['light', 'dark', 'system'];
      return Theme.set(order[(order.indexOf(read()) + 1) % order.length]);
    },
    label(pref) {
      return { light: '亮色', dark: '暗色', system: '跟隨系統' }[pref || read()];
    },
    icon(pref) {
      const p = pref || read();
      if (p === 'dark') {
        return '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>';
      }
      if (p === 'system') {
        return '<rect x="2.5" y="4" width="19" height="13" rx="2"/><path d="M8 20h8M12 17v3"/>';
      }
      return '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>';
    },
    /* 綁一顆按鈕：點擊循環切換，並自己更新圖示與 title */
    bindButton(el, onChange) {
      if (!el) return;
      const paint = () => {
        const svg = el.querySelector('svg');
        if (svg) svg.innerHTML = Theme.icon();
        el.title = '主題：' + Theme.label() + '（點擊切換）';
        el.setAttribute('aria-label', el.title);
      };
      el.addEventListener('click', () => {
        Theme.cycle();
        paint();
        if (onChange) onChange(Theme.get());
      });
      global.addEventListener('alphanote:theme', paint);
      paint();
    },
  };

  // system 模式時跟著系統即時切換
  if (mq) {
    const onSys = () => { if (read() === 'system') apply('system'); };
    mq.addEventListener ? mq.addEventListener('change', onSys) : mq.addListener(onSys);
  }
  // 另一個分頁（例如控制台）改了主題，這邊同步
  global.addEventListener('storage', e => { if (e.key === KEY) apply(read()); });

  apply(read());
  global.AlphaTheme = Theme;
})(window);
