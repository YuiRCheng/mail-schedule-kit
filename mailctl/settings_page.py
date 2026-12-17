# -*- coding: utf-8 -*-
"""设置页面 HTML（同一窗口内切换显示；Indigo Fluent Bento 风格；中英文可切换）。"""

PAGE = r"""<!doctype html>
<html lang="zh-CN" data-theme="auto">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>设置 · MailSchedule</title>
<style>
  :root{
    --bg:#F5F7FA; --card:#FFFFFF; --line:#E2E8F0; --ink:#0F172A; --muted:#475569; --weak:#94A3B8;
    --accent:#4F46E5; --accent-hover:#4338CA; --soft:#EEF2FF;
    --ok:#059669; --ok-bg:#ECFDF5; --err:#DC2626; --err-bg:#FEF2F2; --warn:#D97706; --warn-bg:#FFFBEB;
    --radius:12px; --shadow:0 1px 3px rgba(15,23,42,.08),0 8px 24px rgba(15,23,42,.04);
  }
  html[data-theme="dark"]{
    --bg:#0F172A; --card:#1E293B; --line:#334155; --ink:#F8FAFC; --muted:#CBD5E1; --weak:#94A3B8;
    --accent:#6366F1; --accent-hover:#4F46E5; --soft:#312E81;
    --ok:#34D399; --ok-bg:rgba(5,150,105,.16); --err:#F87171; --err-bg:rgba(220,38,38,.16);
    --warn:#FBBF24; --warn-bg:rgba(217,119,6,.16);
    --shadow:0 1px 3px rgba(0,0,0,.35),0 8px 24px rgba(0,0,0,.25);
  }
  @media (prefers-color-scheme: dark){
    html[data-theme="auto"]{
      --bg:#0F172A; --card:#1E293B; --line:#334155; --ink:#F8FAFC; --muted:#CBD5E1; --weak:#94A3B8;
      --accent:#6366F1; --accent-hover:#4F46E5; --soft:#312E81;
      --ok:#34D399; --ok-bg:rgba(5,150,105,.16); --err:#F87171; --err-bg:rgba(220,38,38,.16);
      --warn:#FBBF24; --warn-bg:rgba(217,119,6,.16);
      --shadow:0 1px 3px rgba(0,0,0,.35),0 8px 24px rgba(0,0,0,.25);
    }
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);transition:background .15s ease,color .15s ease;
       font:14.5px/1.6 "HarmonyOS Sans SC","Inter","Microsoft YaHei UI","PingFang SC",system-ui,sans-serif}
  a{color:var(--accent);text-decoration:none}
  .top{display:flex;align-items:center;gap:14px;padding:18px 24px 4px;max-width:960px;margin:0 auto;flex-wrap:wrap}
  .top h1{font-size:22px;margin:0;letter-spacing:-.2px}
  .top .sp{flex:1}
  .pillrow{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:600;
        padding:4px 11px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--muted)}
  .pill.on{border-color:transparent;background:var(--ok-bg);color:var(--ok)}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--weak);display:inline-block}
  .pill.on .dot{background:var(--ok)}
  .wrap{max-width:960px;margin:0 auto;padding:10px 24px 44px}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  @media (max-width:780px){ .grid{grid-template-columns:1fr} }
  .card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px 18px;
        box-shadow:var(--shadow);transition:border-color .15s ease}
  .card:hover{border-color:var(--accent)}
  .card.wide{grid-column:1 / -1}
  .card h2{font-size:15px;margin:0 0 4px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .card .desc{font-size:12.5px;color:var(--weak);margin:0 0 10px}
  label.f{display:flex;flex-direction:column;gap:4px;margin:9px 0;font-size:12.5px;color:var(--muted)}
  label.f input{padding:9px 11px;border:1px solid var(--line);border-radius:10px;font:inherit;
                background:var(--bg);color:var(--ink);outline:none;transition:border-color .15s ease}
  label.f input:focus{border-color:var(--accent)}
  .row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:8px}
  .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;font:inherit;font-weight:600;font-size:13.5px;
       border-radius:10px;padding:8px 14px;cursor:pointer;border:1px solid var(--line);
       background:var(--card);color:var(--ink);transition:all .15s ease;user-select:none}
  .btn:hover{border-color:var(--accent);color:var(--accent)}
  .btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
  .btn.primary:hover{background:var(--accent-hover);border-color:var(--accent-hover);color:#fff}
  .btn.ghost{background:var(--soft);border-color:transparent;color:var(--accent)}
  .btn[disabled]{opacity:.55;cursor:default;pointer-events:none}
  .hint{color:var(--weak);font-size:12px}
  .msg{font-size:13px;margin-top:8px;white-space:pre-wrap;min-height:20px;line-height:1.55}
  .msg.ok{color:var(--ok)} .msg.err{color:var(--err)} .msg.warn{color:var(--warn)}
  .check{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--muted);cursor:pointer;user-select:none}
  .check input{accent-color:var(--accent);width:15px;height:15px}
  .switch{font-size:12px;font-weight:600;color:var(--muted);border:1px solid var(--line);background:var(--card);
          border-radius:999px;padding:5px 12px;cursor:pointer;font-family:inherit;transition:all .15s ease}
  .switch:hover{border-color:var(--accent);color:var(--accent)}
  select.switch{appearance:none;padding-right:14px}
  code{background:var(--soft);color:var(--accent);padding:1px 6px;border-radius:6px;font-size:12px}
</style>
</head>
<body>
<div class="top">
  <a class="btn ghost" href="report.html"><span data-i18n="back">← 返回日程日报</span></a>
  <h1 data-i18n="title">设置</h1>
  <div class="pillrow" id="pills">
    <span class="pill" id="p_ai"><span class="dot"></span><span id="p_ai_t">AI 接口</span></span>
    <span class="pill" id="p_gm"><span class="dot"></span><span id="p_gm_t">Gmail</span></span>
    <span class="pill" id="p_gg"><span class="dot"></span><span id="p_gg_t">Google 日历</span></span>
    <span class="pill" id="p_watch"><span class="dot"></span><span id="p_watch_t">后台监听</span></span>
  </div>
  <span class="sp"></span>
  <select class="switch" id="langSel" title="语言 / Language">
    <option value="zh">中文</option>
    <option value="en">English</option>
  </select>
  <button class="switch" id="themeBtn" type="button" title="切换明暗模式">主题：跟随系统</button>
</div>
<div class="wrap">
  <div class="grid">

    <section class="card">
      <h2><span data-i18n="s1_title">① AI 接口</span></h2>
      <p class="desc" data-i18n="s1_desc">任何 OpenAI 兼容的 /chat/completions 服务：DeepSeek / OpenAI / Ollama …</p>
      <label class="f"><span data-i18n="l_base">Base URL</span><input id="ai_base" placeholder="https://api.deepseek.com"></label>
      <label class="f"><span data-i18n="l_model">Model</span><input id="ai_model" placeholder="deepseek-flash"></label>
      <label class="f"><span data-i18n="l_key">API Key</span><input id="ai_key" type="password" placeholder="sk-..."></label>
      <div class="row">
        <button class="btn primary" id="btn_ai" onclick="testAI()" data-i18n="b_test_ai">测试连通</button>
        <span class="hint" id="ai_spent"></span>
      </div>
      <div class="msg" id="ai_msg"></div>
    </section>

    <section class="card">
      <h2><span data-i18n="s2_title">② Gmail 收件箱</span></h2>
      <p class="desc" data-i18n="s2_desc">只读 IMAP：不标已读、不删信、不发信。</p>
      <label class="f"><span data-i18n="l_mail">邮箱地址</span><input id="gm_addr" placeholder="you@gmail.com"></label>
      <label class="f"><span data-i18n="l_pw">应用专用密码</span><input id="gm_pw" type="password" placeholder="16 位应用专用密码"></label>
      <div class="hint" data-i18n="s2_hint">Google 账号 → 安全 → 两步验证（先开启）→ 应用专用密码，不是账号登录密码。</div>
      <div class="row">
        <button class="btn primary" id="btn_gm" onclick="testGmail()" data-i18n="b_test_gm">测试连接</button>
        <button class="btn" onclick="openUrl('https://myaccount.google.com/apppasswords')" data-i18n="b_apppw">打开应用密码页面</button>
      </div>
      <div class="msg" id="gm_msg"></div>
    </section>

    <section class="card wide">
      <h2><span data-i18n="s3_title">③ Google 日历</span> <span class="hint" data-i18n="s3_opt">可选 · 不配置也能用本地日程日报</span></h2>
      <p class="desc" data-i18n="s3_desc">首次使用需要自备 OAuth 客户端文件：Google Cloud 控制台 → 启用 Google Calendar API → 创建「桌面应用」OAuth 客户端 → 下载 JSON → 点下面按钮选中它。</p>
      <div class="row">
        <button class="btn" id="btn_secret" onclick="pickSecret()" data-i18n="b_secret">选择 client_secret.json…</button>
        <button class="btn" onclick="openUrl('https://console.cloud.google.com/apis/credentials')" data-i18n="b_console">打开 Cloud 控制台</button>
        <button class="btn primary" id="btn_gauth" onclick="googleAuth()" data-i18n="b_gauth">去 Google 授权</button>
        <button class="btn" id="btn_gcheck" onclick="googleCheck()" data-i18n="b_gcheck">重新检测</button>
      </div>
      <div class="hint" style="margin-top:6px" data-i18n="s3_hint">授权在系统浏览器里完成；完成后自动检测并创建「主日程 / 待确认 / 校巴」三个日历。</div>
      <div class="msg" id="gg_msg"></div>
    </section>

    <section class="card wide">
      <h2><span data-i18n="s4_title">④ 运行</span></h2>
      <div class="row">
        <button class="btn primary" onclick="saveAll()" data-i18n="b_save">保存配置</button>
        <button class="btn" onclick="startWatcher()" data-i18n="b_start">启动后台监听</button>
        <label class="check"><input type="checkbox" id="autostart" onchange="toggleAuto(this.checked)"> <span data-i18n="c_auto">开机自启监听</span></label>
      </div>
      <div class="msg" id="run_msg"></div>
      <div class="hint" id="paths" style="margin-top:6px"></div>
    </section>
  </div>
</div>

<script>
(function(){
  var root = document.documentElement;
  var LANG_KEY = 'mailScheduleLang';
  var lang = 'zh';
  try { lang = localStorage.getItem(LANG_KEY) || 'zh'; } catch(e) {}
  if (lang !== 'en') lang = 'zh';

  var T = {
    zh: {
      back:'← 返回日程日报', title:'设置', p_ai:'AI 接口', p_gm:'Gmail', p_gg:'Google 日历', p_watch:'后台监听',
      s1_title:'① AI 接口', s1_desc:'任何 OpenAI 兼容的 /chat/completions 服务：DeepSeek / OpenAI / Ollama …',
      l_base:'Base URL', l_model:'Model', l_key:'API Key', b_test_ai:'测试连通',
      s2_title:'② Gmail 收件箱', s2_desc:'只读 IMAP：不标已读、不删信、不发信。',
      l_mail:'邮箱地址', l_pw:'应用专用密码', s2_hint:'Google 账号 → 安全 → 两步验证（先开启）→ 应用专用密码，不是账号登录密码。',
      b_test_gm:'测试连接', b_apppw:'打开应用密码页面',
      s3_title:'③ Google 日历', s3_opt:'可选 · 不配置也能用本地日程日报',
      s3_desc:'首次使用需要自备 OAuth 客户端文件：Google Cloud 控制台 → 启用 Google Calendar API → 创建「桌面应用」OAuth 客户端 → 下载 JSON → 点下面按钮选中它。',
      b_secret:'选择 client_secret.json…', b_console:'打开 Cloud 控制台', b_gauth:'去 Google 授权', b_gcheck:'重新检测',
      s3_hint:'授权在系统浏览器里完成；完成后自动检测并创建「主日程 / 待确认 / 校巴」三个日历。',
      s4_title:'④ 运行', b_save:'保存配置', b_start:'启动后台监听', c_auto:'开机自启监听',
      th_auto:'主题：跟随系统', th_light:'主题：浅色', th_dark:'主题：深色',
      ph_pw:'16 位应用专用密码', ph_key:'sk-...',
      saved:'✅ 配置已保存', saving:'保存中…', testing:'检测中…', checking:'检测中…',
      auth_wait:'正在打开浏览器授权页… 请在浏览器里完成 Google 授权（完成后这里自动显示结果）',
      secret_wait:'请在弹出的文件框里选择 client_secret.json…', dir:'数据目录：', fee:'本月 AI 调用 '
    },
    en: {
      back:'← Back to Daily Report', title:'Settings', p_ai:'AI API', p_gm:'Gmail', p_gg:'Google Calendar', p_watch:'Watcher',
      s1_title:'① AI API', s1_desc:'Any OpenAI-compatible /chat/completions service: DeepSeek / OpenAI / Ollama …',
      l_base:'Base URL', l_model:'Model', l_key:'API Key', b_test_ai:'Test connection',
      s2_title:'② Gmail inbox', s2_desc:'Read-only IMAP: never marks read, deletes or sends mail.',
      l_mail:'Email address', l_pw:'App password', s2_hint:'Google Account → Security → 2-Step Verification (enable first) → App passwords. Not your login password.',
      b_test_gm:'Test connection', b_apppw:'Open App Passwords page',
      s3_title:'③ Google Calendar', s3_opt:'optional · local report works without it',
      s3_desc:'You need your own OAuth client file: Google Cloud Console → enable Google Calendar API → create a “Desktop app” OAuth client → download JSON → pick it below.',
      b_secret:'Choose client_secret.json…', b_console:'Open Cloud Console', b_gauth:'Authorize with Google', b_gcheck:'Re-check',
      s3_hint:'Authorization happens in your system browser; it then auto-checks and creates three calendars: Main / Pending / Bus.',
      s4_title:'④ Runtime', b_save:'Save settings', b_start:'Start background watcher', c_auto:'Start watcher at login',
      th_auto:'Theme: System', th_light:'Theme: Light', th_dark:'Theme: Dark',
      ph_pw:'16-char app password', ph_key:'sk-...',
      saved:'✅ Settings saved', saving:'Saving…', testing:'Testing…', checking:'Checking…',
      auth_wait:'Opening browser for Google authorization… finish it there (result shows up here automatically)',
      secret_wait:'Pick client_secret.json in the file dialog…', dir:'Data folder: ', fee:'AI calls this month: '
    }
  };
  function t(k){ return (T[lang] || T.zh)[k] || (T.zh[k] || k); }
  function applyStatic(){
    document.querySelectorAll('[data-i18n]').forEach(function(el){
      var k = el.getAttribute('data-i18n'); el.textContent = t(k);
    });
    var pw = document.getElementById('gm_pw'); if (pw) pw.placeholder = t('ph_pw');
    var ak = document.getElementById('ai_key'); if (ak) ak.placeholder = t('ph_key');
    ['p_ai_t','p_gm_t','p_gg_t','p_watch_t'].forEach(function(id){
      var el = document.getElementById(id); if (el) el.textContent = t(id);
    });
    document.documentElement.lang = (lang === 'en') ? 'en' : 'zh-CN';
  }

  // theme
  var themeBtn = document.getElementById('themeBtn');
  var modes = ['auto','light','dark'];
  var labels = {auto:function(){return t('th_auto');}, light:function(){return t('th_light');}, dark:function(){return t('th_dark');}};
  var saved = 'auto';
  try { saved = localStorage.getItem('dailyReportTheme') || 'auto'; } catch(e) {}
  if (modes.indexOf(saved) === -1) saved = 'auto';
  function setTheme(m){
    root.setAttribute('data-theme', m);
    if (themeBtn) themeBtn.textContent = labels[m]();
    try { localStorage.setItem('dailyReportTheme', m); } catch(e) {}
  }
  setTheme(saved);
  if (themeBtn) themeBtn.onclick = function(){
    var cur = root.getAttribute('data-theme') || 'auto';
    setTheme(modes[(modes.indexOf(cur) + 1) % modes.length]);
  };

  window.el = function(id){ return document.getElementById(id); };
  window.setMsg = function(id, kind, text){
    var n = el(id); if (!n) return;
    n.className = 'msg' + (kind ? ' ' + kind : '');
    n.textContent = text || '';
  };
  window.openUrl = function(u){ try { window.pywebview.api.open_url(u); } catch(e){ window.open(u); } };
  window.collect = function(){
    return {
      base_url: el('ai_base').value.trim(),
      model: el('ai_model').value.trim(),
      api_key: el('ai_key').value.trim(),
      address: el('gm_addr').value.trim(),
      app_password: el('gm_pw').value.trim().replace(/\s+/g,''),
      autostart: el('autostart').checked
    };
  };
  window.renderState = function(s){
    if (!s) return;
    if (!el('ai_base').value) el('ai_base').value = s.ai.base_url || '';
    if (!el('ai_model').value) el('ai_model').value = s.ai.model || '';
    if (!el('ai_key').value) el('ai_key').value = s.ai.api_key || '';
    if (!el('gm_addr').value) el('gm_addr').value = s.gmail.address || '';
    if (!el('gm_pw').value) el('gm_pw').value = s.gmail.app_password || '';
    el('autostart').checked = !!s.autostart;
    var st = s.status || {};
    function pill(id, tid, on){
      var p = el(id); if (!p) return;
      p.className = 'pill' + (on ? ' on' : '');
      var tx = el(tid); if (tx) tx.textContent = t(tid);
      p.title = '';
    }
    pill('p_ai', 'p_ai_t', st.ai); pill('p_gm', 'p_gm_t', st.gmail);
    pill('p_gg', 'p_gg_t', st.google); pill('p_watch', 'p_watch_t', s.watcher_running);
    var fee = s.ai_fee || '';
    if (fee) fee = fee.replace('本月 AI 调用 ', t('fee')).replace(/≈¥([\d.]+)/, '≈¥$1');
    el('ai_spent').textContent = fee;
    el('paths').textContent = t('dir') + (s.data_dir || '');
    if (s.lang && !window.__langInit) {
      window.__langInit = true;
      if (s.lang !== lang) { lang = s.lang; try{localStorage.setItem(LANG_KEY, lang);}catch(e){} applyStatic(); setTheme(saved); }
      var sel = el('langSel'); if (sel) sel.value = lang;
    }
  };
  window.refresh = async function(){
    try {
      if (!window.pywebview || !window.pywebview.api) return;
      renderState(await window.pywebview.api.get_state());
    } catch(e){}
  };
  window.testAI = async function(){
    var b = el('btn_ai'); b.setAttribute('disabled',''); setMsg('ai_msg','', t('testing'));
    try {
      var r = await window.pywebview.api.test_ai(collect());
      setMsg('ai_msg', r.ok ? 'ok' : 'err', (r.ok ? '✅ ' : '❌ ') + r.msg);
    } catch(e){ setMsg('ai_msg','err','❌ ' + e); }
    b.removeAttribute('disabled'); refresh();
  };
  window.testGmail = async function(){
    var b = el('btn_gm'); b.setAttribute('disabled',''); setMsg('gm_msg','', t('testing'));
    try {
      var r = await window.pywebview.api.test_gmail(collect());
      setMsg('gm_msg', r.ok ? 'ok' : 'err', (r.ok ? '✅ ' : '❌ ') + r.msg);
    } catch(e){ setMsg('gm_msg','err','❌ ' + e); }
    b.removeAttribute('disabled'); refresh();
  };
  window.pickSecret = async function(){
    setMsg('gg_msg','', t('secret_wait'));
    try {
      var r = await window.pywebview.api.pick_client_secret();
      setMsg('gg_msg', r.ok ? 'ok' : 'warn', (r.ok ? '✅ ' : '') + r.msg);
    } catch(e){ setMsg('gg_msg','err','❌ ' + e); }
    refresh();
  };
  var gTimer = null;
  window.googleAuth = async function(){
    el('btn_gauth').setAttribute('disabled','');
    setMsg('gg_msg','warn', t('auth_wait'));
    try { await window.pywebview.api.google_start_auth(); }
    catch(e){ setMsg('gg_msg','err','❌ ' + e); el('btn_gauth').removeAttribute('disabled'); return; }
    if (gTimer) clearInterval(gTimer);
    gTimer = setInterval(async function(){
      try {
        var r = await window.pywebview.api.google_poll();
        if (r && r.done){
          clearInterval(gTimer); gTimer = null;
          setMsg('gg_msg', r.ok ? 'ok' : 'err', (r.ok ? '✅ ' : '❌ ') + r.msg);
          el('btn_gauth').removeAttribute('disabled');
          refresh();
        }
      } catch(e){}
    }, 1200);
  };
  window.googleCheck = async function(){
    el('btn_gcheck').setAttribute('disabled',''); setMsg('gg_msg','', t('checking'));
    try {
      var r = await window.pywebview.api.google_check();
      setMsg('gg_msg', r.ok ? 'ok' : 'err', (r.ok ? '✅ ' : '❌ ') + r.msg);
    } catch(e){ setMsg('gg_msg','err','❌ ' + e); }
    el('btn_gcheck').removeAttribute('disabled'); refresh();
  };
  window.saveAll = async function(){
    setMsg('run_msg','', t('saving'));
    try { await window.pywebview.api.save_settings(collect()); setMsg('run_msg','ok', t('saved')); }
    catch(e){ setMsg('run_msg','err','❌ ' + e); }
    refresh();
  };
  window.startWatcher = async function(){
    try {
      var r = await window.pywebview.api.start_watcher();
      setMsg('run_msg', r.ok ? 'ok' : 'warn', (r.ok ? '✅ ' : '') + r.msg);
    } catch(e){ setMsg('run_msg','err','❌ ' + e); }
    refresh();
  };
  window.toggleAuto = async function(on){
    try { await window.pywebview.api.set_autostart(!!on); } catch(e){}
    refresh();
  };
  var langSel = document.getElementById('langSel');
  langSel.value = lang;
  langSel.onchange = function(){
    lang = (langSel.value === 'en') ? 'en' : 'zh';
    try { localStorage.setItem(LANG_KEY, lang); } catch(e) {}
    try { if (window.pywebview && window.pywebview.api && window.pywebview.api.set_language) window.pywebview.api.set_language(lang); } catch(e) {}
    applyStatic(); setTheme(root.getAttribute('data-theme') || 'auto');
  };

  applyStatic();
  if (lang === 'en') setTheme(root.getAttribute('data-theme') || 'auto');
  function onReady(){
    try { window.pywebview.api.set_page('settings'); } catch(e) {}
    refresh();
  }
  window.addEventListener('pywebviewready', onReady);
  setTimeout(onReady, 900);
})();
</script>
</body>
</html>
"""
