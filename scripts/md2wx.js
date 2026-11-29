#!/usr/bin/env node
/**
 * md2wx — Markdown → 微信公众号可直接粘贴的内联样式 HTML
 * ==========================================================
 * 定位：把 doocs/md（13552★）的渲染引擎接进自动化管道。
 *      不自研排版，只补 doocs 输出到公众号之间缺的那几步。
 *
 * doocs 的 macOS 版 mdr render 直接输出**不能**粘进公众号：
 *   · 输出 4 个 <style> 块 + class 选择器 → 公众号全过滤，样式丢失
 *   · 引用 var(--foreground) 等变量但输出里没定义 → 颜色失效
 *   · 用 hsl(0 0% 9%) 空格分隔语法 → 旧 WebView 不认
 * 本脚本依次补上：包 #output 容器 → juice 内联 → hsl 转 hex → 剥离 class
 *
 * 用法：
 *   node md2wx.js input.md                       # 输出到 stdout
 *   node md2wx.js input.md -o out.html           # 写文件
 *   echo "# hi" | node md2wx.js -                # 从 stdin 读
 *   node md2wx.js input.md --theme grace --color "#1a6d3c"
 *   node md2wx.js input.md --check               # 只做自检不输出（CI 用）
 *
 * 自检不通过（有 style 块 / var 残留 / hsl 残留）时退出码 1。
 */

const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

// md-render-cli 装在项目根（../node_modules），本脚本在 scripts/ 下。
// 用 require.resolve 让它自己找，避免写死相对路径层级。
function findMdr() {
  const path = require('path');
  const candidates = [
    path.join(__dirname, '..', 'node_modules', 'md-render-cli', 'bin', 'mdr.mjs'),
    path.join(__dirname, 'node_modules', 'md-render-cli', 'bin', 'mdr.mjs'),
  ];
  for (const c of candidates) if (fs.existsSync(c)) return c;
  throw new Error('找不到 md-render-cli，请先在项目根执行: npm install md-render-cli juice');
}
const MD_CLI = findMdr();

// doocs 输出引用了这些变量但没在 :root 里定义（它们来自官网全局 CSS）。
// 缺了会导致正文变成 hsl(var(--foreground)) 这种无效值 → 微信里默认黑/透明。
const VAR_FALLBACK = {
  '--foreground': '0 0% 9%',
  '--blockquote-background': '#f7f7f7',
  '--blockquote-color': '#57606a',
  '--border': '#d0d7de',
};

function parseArgs(argv) {
  const o = { input: null, out: null, theme: 'grace', color: null, check: false, title: '' };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === '-o' || a === '--output') o.out = argv[++i];
    else if (a === '--theme') o.theme = argv[++i];
    else if (a === '--color' || a === '--primary-color') o.color = argv[++i];
    else if (a === '--check') o.check = true;
    else if (a === '--title') o.title = argv[++i];
    else if (!a.startsWith('-')) o.input = a;
    else if (a === '-') o.input = '-';
  }
  return o;
}

/** 调 doocs 引擎渲染原始 HTML（含 <style> 块） */
function renderRaw(mdPath, opts) {
  const args = [MD_CLI, 'render'];
  if (mdPath === '-') args.push('-');
  else args.push(mdPath);
  if (opts.theme) args.push('--theme', opts.theme);
  if (opts.color) args.push('--primary-color', opts.color);
  return execFileSync(process.execPath, args, {
    encoding: 'utf8',
    maxBuffer: 32 * 1024 * 1024,
    stdio: ['pipe', 'pipe', 'pipe'],
  });
}

/** hsl(0 0% 9%) / hsl(215,100%,25%) → #171717，兼容旧 WebView */
function hslToHex(h, s, l) {
  s /= 100; l /= 100;
  const k = n => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const f = n => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
  const x = v => Math.round(255 * v).toString(16).padStart(2, '0');
  return '#' + x(f(0)) + x(f(8)) + x(f(4));
}

/**
 * color-mix(in srgb, <color> <pct>%, transparent) → rgba()
 * doocs 用它做半透明边框（实测 6 处）。juice 无法内联 color-mix，
 * 微信也不支持，留着会让边框整条丢失。
 */
function replaceColorMix(str) {
  const hex2rgb = h => {
    h = h.replace('#', '');
    if (h.length === 3) h = h.split('').map(c => c + c).join('');
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  };
  return str
    .replace(
      /color-mix\(\s*in\s+srgb\s*,\s*(#[0-9a-fA-F]{3,8})\s+([\d.]+)%\s*,\s*transparent\s*\)/g,
      (_, hex, pct) => {
        const [r, g, b] = hex2rgb(hex);
        return `rgba(${r}, ${g}, ${b}, ${(parseFloat(pct) / 100).toFixed(3)})`;
      }
    )
    .replace(
      /color-mix\(\s*in\s+srgb\s*,\s*transparent\s+([\d.]+)%\s*,\s*(#[0-9a-fA-F]{3,8})\s*\)/g,
      (_, pct, hex) => {
        const [r, g, b] = hex2rgb(hex);
        return `rgba(${r}, ${g}, ${b}, ${(1 - parseFloat(pct) / 100).toFixed(3)})`;
      }
    );
}

function replaceHsl(str) {
  // 空格分隔形式
  str = str.replace(/hsl\(\s*([\d.]+)\s+([\d.]+)%\s+([\d.]+)%\s*\)/g,
    (_, h, s, l) => hslToHex(+h, +s, +l));
  // 逗号分隔形式
  str = str.replace(/hsl\(\s*([\d.]+)\s*,\s*([\d.]+)%\s*,\s*([\d.]+)%\s*\)/g,
    (_, h, s, l) => hslToHex(+h, +s, +l));
  return str;
}

function extractVars(css) {
  const vars = {};
  const re = /:root\s*\{([^}]*)\}/g;
  let m;
  while ((m = re.exec(css))) {
    m[1].split(';').forEach(line => {
      const kv = line.match(/(--[\w-]+)\s*:\s*(.+)/);
      if (kv) vars[kv[1].trim()] = kv[2].trim();
    });
  }
  return vars;
}

function resolveVars(html, vars) {
  let out = html;
  for (const [k, v] of Object.entries(vars)) {
    out = out.split(`var(${k})`).join(v);
    out = out.split(`var(${k}, `.replace(', ', ',')).join(v); // var(--x, fallback) 兜底
  }
  return out;
}

function main() {
  const o = parseArgs(process.argv);
  if (!o.input) {
    console.error('用法: node md2wx.js <file.md|-|--check> [-o out.html] [--theme grace] [--color "#1a6d3c"]');
    process.exit(2);
  }

  // juice 12.x 是 ESM/CJS 双发布，require 拿到的是 { juice } 而非函数本身。
  // 直接 juice(...) 会报 "juice is not a function"（实测踩到）。
  const juiceMod = require('juice');
  const juice = typeof juiceMod === 'function' ? juiceMod
              : (juiceMod.juice || juiceMod.default || juiceMod.default?.juice);
  if (typeof juice !== 'function') {
    console.error('juice 加载失败，模块导出结构：', Object.keys(juiceMod || {}));
    process.exit(2);
  }

  // 1) doocs 渲染
  let html = renderRaw(o.input, o);

  // 2) 收集并补全 CSS 变量（doocs 输出的 :root 只含 3 个）
  const vars = { ...VAR_FALLBACK, ...extractVars(html) };
  // 主色：命令行指定 > doocs 输出里的 --md-primary-color > 默认
  const primaryColor = o.color || vars['--md-primary-color'] || '#0F4C81';
  html = resolveVars(html, vars);

  // 3) color-mix → rgba，再 hsl → hex（都在 juice 之前做，
  //    juice 解析不了这些现代颜色函数）
  html = replaceColorMix(html);
  html = replaceHsl(html);

  // 4) 包裹 #output 容器：doocs 的 CSS 大量以 #output 为前缀，
  //    不包这层，juice 匹配不到选择器 → 内联出来是空的（实测踩到）
  const idx = html.search(/<section[^>]*class="[^"]*container/);
  if (idx < 0) {
    console.error('渲染结果里找不到 <section class="container">，doocs 输出格式可能变了');
    process.exit(1);
  }
  const wrapped = html.slice(0, idx) + '<div id="output">' + html.slice(idx) + '</div>';

  // 5) juice 内联 + 移除 style 块
  let out = juice(wrapped, {
    inlinePseudoElements: false,
    preserveImportant: true,
    removeStyleTags: true,
  });

  // 6) 只保留 section 本体，剥掉 #output 外壳
  const a = out.search(/<section[^>]*class="[^"]*container/);
  const b = out.lastIndexOf('</section>');
  if (a >= 0 && b > a) out = out.slice(a, b + '</section>'.length);

  // 7) 剥 class 属性（公众号不认，留着只是噪音）
  out = out.replace(/\sclass="[^"]*"/g, '').replace(/\sid="[^"]*"/g, '');

  // 7.5) 兜底修补 juice 内联不完全的地方（都是实测踩到的）
  //   a) <p> 拿不到样式：doocs 的 p 规则是纯 p 选择器 + 空的 #output p 规则，
  //      juice 在 #output 作用域下会漏掉 → 手机上段间距、行距全乱
  //   b) thead/th 拿到 color:#fff 但没有背景色 → 白字白底，表头看不见
  const pStyle = 'margin: 1.5em 8px; letter-spacing: 0.1em; color: #171717; line-height: 1.75;';
  out = out.replace(/<p>/g, `<p style="${pStyle}">`);

  // 往已有 style 属性里追加一条声明；没有 style 就新建一个。
  // 注意：不能用字符串拼 `; background: x;` 接在属性后面——那会把声明写到引号外，
  // 变成非法属性（实测踩到：生成了 style="color:#fff;"; background:#0F4C81;;）
  const addDecl = (styleStr, decl) => {
    const s = (styleStr || '').trim().replace(/;+$/, '');
    return s ? `${s}; ${decl}` : decl;
  };

  // 只处理真正的表头：<thead ...> 与 <th ...>，用词边界避免 <th 匹配到 <thead
  const fixHeader = (tagName) => (m, attrs) => {
    const styleM = attrs.match(/style="([^"]*)"/);
    const style = styleM ? styleM[1] : '';
    const hasBg = /background/i.test(style);
    const whiteText = /color\s*:\s*#fff/i.test(style);
    if (!whiteText || hasBg) return m;

    const newStyle = addDecl(style, `background: ${primaryColor}`);
    if (styleM) {
      return `<${tagName}${attrs.replace(styleM[0], `style="${newStyle}"`)}>`;
    }
    return `<${tagName} style="${newStyle}"${attrs}>`;
  };

  out = out.replace(/<thead(?![a-z])([^>]*)>/g, fixHeader('thead'));
  out = out.replace(/<th(?![a-z])([^>]*)>/g, fixHeader('th'));

  // 8) 自检
  const checks = {
    style_blocks: (out.match(/<style/gi) || []).length,
    css_vars: (out.match(/var\(--/g) || []).length,
    hsl_space: (out.match(/hsl\(/g) || []).length,
    color_mix: (out.match(/color-mix/gi) || []).length,
    class_attrs: (out.match(/\sclass=/g) || []).length,
    inline_styles: (out.match(/style="/g) || []).length,
    // 无样式元素：公众号里会退回浏览器默认（间距错乱、字号不对）
    bare_p: (out.match(/<p>/g) || []).length,
    bytes: Buffer.byteLength(out, 'utf8'),
  };
  const clean = checks.style_blocks === 0 && checks.css_vars === 0 &&
                checks.hsl_space === 0 && checks.color_mix === 0 &&
                checks.class_attrs === 0;

  if (o.check) {
    console.error(JSON.stringify(checks, null, 2));
    process.exit(clean ? 0 : 1);
  }

  if (o.out) {
    fs.mkdirSync(path.dirname(path.resolve(o.out)), { recursive: true });
    fs.writeFileSync(o.out, out, 'utf8');
    console.error(JSON.stringify({ ok: clean, out: path.resolve(o.out), ...checks }));
  } else {
    process.stdout.write(out);
    console.error(JSON.stringify({ ok: clean, ...checks }));
  }
  process.exit(clean ? 0 : 1);
}

main();
