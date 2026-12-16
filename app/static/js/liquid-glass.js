/* ============================================================
   Liquid Glass runtime — 原生物理光学交互层
   - WebGL 液态极光背景（棱镜 RGB 色散 + 流体噪声，供玻璃背景折射）
   - 指针高光跟踪 + 3D 弹簧倾斜（iOS 风格阻尼弹簧）
   - 分段控件滑动玻璃指示器（App Store 底栏式果冻过渡）
   不依赖 Vue / 构建工具，直接与现有 vanilla SPA 共存。
   ============================================================ */
(function () {
  "use strict";

  var reduceMotionQuery =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
  function prefersReducedMotion() {
    return !!(reduceMotionQuery && reduceMotionQuery.matches);
  }

  /* ------------------------------------------------------------
     1. WebGL 液态极光背景
     ------------------------------------------------------------ */
  var AURORA_FRAG = [
    "precision highp float;",
    "uniform vec2 uRes;",
    "uniform float uTime;",
    "uniform float uDark;",
    "varying vec2 vUv;",
    "float hash(vec2 p) {",
    "  p = fract(p * vec2(123.34, 456.21));",
    "  p += dot(p, p + 45.32);",
    "  return fract(p.x * p.y);",
    "}",
    "float noise(vec2 p) {",
    "  vec2 i = floor(p);",
    "  vec2 f = fract(p);",
    "  vec2 u = f * f * (3.0 - 2.0 * f);",
    "  float a = hash(i);",
    "  float b = hash(i + vec2(1.0, 0.0));",
    "  float c = hash(i + vec2(0.0, 1.0));",
    "  float d = hash(i + vec2(1.0, 1.0));",
    "  return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);",
    "}",
    "float fbm(vec2 p) {",
    "  float v = 0.0;",
    "  float a = 0.5;",
    "  mat2 m = mat2(0.80, -0.60, 0.60, 0.80);",
    "  for (int i = 0; i < 5; i++) {",
    "    v += a * noise(p);",
    "    p = m * p * 2.03 + vec2(11.7, 5.3);",
    "    a *= 0.5;",
    "  }",
    "  return v;",
    "}",
    "void main() {",
    "  vec2 uv = vUv;",
    "  uv.x *= uRes.x / max(uRes.y, 1.0);",
    "  float t = uTime * 0.055;",
    "  vec2 p = uv * 1.55 + vec2(0.0, t * 0.35);",
    "  vec2 warp = vec2(",
    "    fbm(p + vec2(t, -t * 0.7)),",
    "    fbm(p + vec2(5.2, 1.3) + vec2(-t * 0.8, t * 0.55))",
    "  );",
    "  vec2 q = p + 1.55 * (warp - 0.5);",
    "  // 棱镜 RGB 色散：三个通道对同一流场做微小错位采样",
    "  // 色相随流场缓慢漂移：青 → 紫 → 暖橙 / 薄荷",
    "  float field = fbm(q * 0.95);",
    "  float hue = clamp(0.5 + (warp.x - warp.y) * 1.7 + 0.22 * sin(p.x * 0.8 + p.y * 0.6 + t * 2.0), 0.0, 1.0);",
    "  vec3 c1 = vec3(0.25, 0.80, 0.88); // 青",
    "  vec3 c2 = vec3(1.00, 0.68, 0.42); // 暖橙",
    "  vec3 c3 = vec3(0.58, 0.48, 1.00); // 紫",
    "  vec3 c4 = vec3(0.42, 0.92, 0.68); // 薄荷",
    "  vec3 tint = mix(c1, c3, smoothstep(0.0, 0.48, hue));",
    "  tint = mix(tint, c2, smoothstep(0.48, 0.78, hue));",
    "  tint = mix(tint, c4, smoothstep(0.78, 1.0, hue));",
    "  // 棱镜 RGB 色散：三个通道错位采样同一流场",
    "  float maskR = smoothstep(0.30, 0.78, fbm(q + vec2(0.055, 0.01)));",
    "  float maskG = smoothstep(0.30, 0.78, field);",
    "  float maskB = smoothstep(0.30, 0.78, fbm(q - vec2(0.055, 0.01)));",
    "  vec3 col = tint * vec3(mix(0.68, 1.0, maskR), mix(0.68, 1.0, maskG), mix(0.68, 1.0, maskB));",
    "  float shape = smoothstep(0.26, 0.76, field);",
    "  // 丝绸光带",
    "  float band = sin((q.x * 1.6 + q.y * 1.1) + 3.0 * warp.x + t * 3.2);",
    "  float silk = smoothstep(-0.35, 0.85, band) * smoothstep(0.18, 0.8, fbm(q * 1.35));",
    "  float caustic = pow(max(0.0, 1.0 - abs(fbm(q * 1.9 + vec2(t * 0.4, -t * 0.3)) - 0.5) * 4.2), 3.0);",
    "",
    "  // 边缘轻暗角，保证前景玻璃层次",
    "  vec2 vc = vec2(0.5 * (uRes.x / max(uRes.y, 1.0)), 0.48);",
    "  float vig = 1.0 - smoothstep(0.25, 1.35, length(uv - vc));",
    "  col *= mix(0.86, 1.0, vig);",
    "",
    "  vec3 lightBase = vec3(0.86, 0.92, 0.95);",
    "  vec3 darkBase = vec3(0.028, 0.048, 0.075);",
    "  vec3 base = mix(lightBase, darkBase, uDark);",
    "  float lightMix = mix(0.26, 0.62, shape) * mix(1.0, 1.28, uDark);",
    "  vec3 outCol = mix(base, col, clamp(lightMix, 0.0, 0.94));",
    "  outCol += vec3(1.0, 0.97, 0.92) * silk * mix(0.08, 0.14, uDark);",
    "  outCol += vec3(1.0, 0.98, 0.95) * caustic * mix(0.09, 0.16, uDark);",
    "  gl_FragColor = vec4(outCol, 1.0);",
    "}"
  ].join("\n");

  var AURORA_VERT = [
    "attribute vec2 aPos;",
    "varying vec2 vUv;",
    "void main() {",
    "  vUv = aPos * 0.5 + 0.5;",
    "  gl_Position = vec4(aPos, 0.0, 1.0);",
    "}"
  ].join("\n");

  function injectFallbackAmbient() {
    if (document.querySelector(".lg-ambient")) return;
    var div = document.createElement("div");
    div.className = "lg-ambient";
    div.setAttribute("aria-hidden", "true");
    div.innerHTML = "<i></i><i></i><i></i><i></i>";
    document.body.insertBefore(div, document.body.firstChild);
  }

  function initAurora() {
    var canvas = document.createElement("canvas");
    canvas.className = "lg-aurora";
    canvas.setAttribute("aria-hidden", "true");
    var gl = null;
    try {
      gl =
        canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, stencil: false }) ||
        canvas.getContext("experimental-webgl", { alpha: false, depth: false, stencil: false });
    } catch (e) {
      gl = null;
    }
    if (!gl) {
      injectFallbackAmbient();
      return;
    }
    try {
      var compile = function (type, src) {
        var sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
          throw new Error(gl.getShaderInfoLog(sh) || "shader compile failed");
        }
        return sh;
      };
      var vs = compile(gl.VERTEX_SHADER, AURORA_VERT);
      var fs = compile(gl.FRAGMENT_SHADER, AURORA_FRAG);
      var prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        throw new Error(gl.getProgramInfoLog(prog) || "program link failed");
      }
      gl.useProgram(prog);

      var buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(
        gl.ARRAY_BUFFER,
        new Float32Array([-1, -1, 3, -1, -1, 3]),
        gl.STATIC_DRAW
      );
      var loc = gl.getAttribLocation(prog, "aPos");
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

      var uRes = gl.getUniformLocation(prog, "uRes");
      var uTime = gl.getUniformLocation(prog, "uTime");
      var uDark = gl.getUniformLocation(prog, "uDark");

      var dark = 0;
      function readDark() {
        dark = document.documentElement.dataset.theme === "dark" ? 1 : 0;
      }
      readDark();

      function resize() {
        var scale = Math.min(window.devicePixelRatio || 1, 1.5) * 0.5;
        var w = Math.max(1, Math.floor(window.innerWidth * scale));
        var h = Math.max(1, Math.floor(window.innerHeight * scale));
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w;
          canvas.height = h;
        }
        gl.viewport(0, 0, w, h);
        gl.uniform2f(uRes, w, h);
      }

      resize();
      document.body.insertBefore(canvas, document.body.firstChild);

      var start = performance.now();
      var lastFrame = 0;
      var rafId = 0;
      var staticMode = prefersReducedMotion();
      function render(now) {
        rafId = 0;
        if (document.hidden) return;
        // 约 30fps 足够柔滑，降低 GPU 占用
        if (now - lastFrame < 30 && !staticMode) {
          rafId = requestAnimationFrame(render);
          return;
        }
        lastFrame = now;
        gl.uniform1f(uTime, staticMode ? 7.5 : (now - start) / 1000);
        gl.uniform1f(uDark, dark);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        if (!staticMode && !document.hidden) rafId = requestAnimationFrame(render);
      }
      function kick() {
        if (!rafId && !document.hidden) rafId = requestAnimationFrame(render);
      }
      kick();

      window.addEventListener("resize", function () {
        resize();
        kick();
      }, { passive: true });
      document.addEventListener("visibilitychange", function () {
        if (!document.hidden) {
          resize();
          kick();
        }
      });
      if (window.ResizeObserver) {
        // 兜底：视口尺寸变化（含移动端地址栏收缩）
        var ro = new ResizeObserver(function () {
          resize();
          kick();
        });
        ro.observe(document.documentElement);
      }
      if (window.MutationObserver) {
        var mo = new MutationObserver(function () {
          var prev = dark;
          readDark();
          if (prev !== dark) kick();
        });
        mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
      }
      if (reduceMotionQuery && reduceMotionQuery.addEventListener) {
        reduceMotionQuery.addEventListener("change", function () {
          staticMode = prefersReducedMotion();
          kick();
        });
      }
      canvas.addEventListener("webglcontextlost", function (ev) {
        ev.preventDefault();
        if (rafId) cancelAnimationFrame(rafId);
        rafId = 0;
        canvas.remove();
        injectFallbackAmbient();
      });
    } catch (err) {
      try {
        if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
      } catch (e) {}
      injectFallbackAmbient();
    }
  }

  /* ------------------------------------------------------------
     2. 指针高光 + 3D 弹簧倾斜
     ------------------------------------------------------------ */
  var GLARE_SELECTOR = [
    ".topbar",
    ".shelf-toolbar",
    ".shelf-card",
    ".book-card",
    ".chapter-item",
    ".desk-modal-panel",
    ".chat-agent-chip",
    ".chat-input textarea",
    ".tabs",
    ".video-top-nav",
    ".lib-card",
    ".scene-card",
    ".cast-card",
    ".video-purify-card",
    ".video-confirm-card",
    ".chat-msg"
  ].join(",");

  var TILT_SELECTOR = ".shelf-card";

  function initPointerPhysics() {
    if (prefersReducedMotion()) return;
    var springs = new Map();
    var rafId = 0;
    var lastTs = 0;

    function getState(el) {
      var s = springs.get(el);
      if (!s) {
        s = {
          rx: 0, ry: 0, vx: 0, vy: 0,
          trx: 0, tryy: 0,
          settled: false
        };
        springs.set(el, s);
      }
      return s;
    }

    function startLoop() {
      if (rafId) return;
      lastTs = 0;
      rafId = requestAnimationFrame(step);
    }

    function step(now) {
      rafId = 0;
      var dt = lastTs ? Math.min(0.032, (now - lastTs) / 1000) : 0.016;
      lastTs = now;
      var alive = false;
      var stiffness = 190;
      var damping = 21;
      springs.forEach(function (s, el) {
        // 阻尼弹簧积分（半隐式欧拉，两子步保证稳定）
        for (var i = 0; i < 2; i++) {
          var h = dt / 2;
          var ax = -stiffness * (s.rx - s.trx) - damping * s.vx;
          var ay = -stiffness * (s.ry - s.tryy) - damping * s.vy;
          s.vx += ax * h;
          s.vy += ay * h;
          s.rx += s.vx * h;
          s.ry += s.vy * h;
        }
        var calm =
          Math.abs(s.rx) < 0.035 &&
          Math.abs(s.ry) < 0.035 &&
          Math.abs(s.vx) < 0.06 &&
          Math.abs(s.vy) < 0.06 &&
          s.trx === 0 &&
          s.tryy === 0;
        if (calm) {
          s.rx = 0; s.ry = 0; s.vx = 0; s.vy = 0;
          el.style.setProperty("--lg-rx", "0deg");
          el.style.setProperty("--lg-ry", "0deg");
          springs.delete(el);
        } else {
          alive = true;
          el.style.setProperty("--lg-rx", s.rx.toFixed(3) + "deg");
          el.style.setProperty("--lg-ry", s.ry.toFixed(3) + "deg");
        }
      });
      if (alive) rafId = requestAnimationFrame(step);
    }

    var latestMove = null;
    var moveRaf = 0;
    function handleMove(ev) {
      if (ev.pointerType === "touch") return;
      latestMove = ev;
      if (moveRaf) return;
      moveRaf = requestAnimationFrame(function () {
        moveRaf = 0;
        var e = latestMove;
        latestMove = null;
        if (!e) return;
        var target = e.target && e.target.closest ? e.target.closest(GLARE_SELECTOR) : null;
        if (!target) return;
        if (!target.classList.contains("lg-glare")) target.classList.add("lg-glare");
        var rect = target.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        var px = (e.clientX - rect.left) / rect.width;
        var py = (e.clientY - rect.top) / rect.height;
        target.style.setProperty("--lg-mx", (px * 100).toFixed(1) + "%");
        target.style.setProperty("--lg-my", (py * 100).toFixed(1) + "%");

        if (target.matches(TILT_SELECTOR)) {
          var s = getState(target);
          var maxY = 5.4;
          var maxX = 4.2;
          s.tryy = Math.max(-maxY, Math.min(maxY, (px - 0.5) * 2 * maxY));
          s.trx = Math.max(-maxX, Math.min(maxX, (0.5 - py) * 2 * maxX));
          startLoop();
        }
      });
    }

    document.addEventListener("pointermove", handleMove, { passive: true });

    document.addEventListener("pointerout", function (ev) {
      if (ev.pointerType === "touch") return;
      var from = ev.target && ev.target.closest ? ev.target.closest(TILT_SELECTOR) : null;
      var to = ev.relatedTarget && ev.relatedTarget.closest ? ev.relatedTarget.closest(TILT_SELECTOR) : null;
      if (from && from !== to) {
        var s = springs.get(from);
        if (s) {
          s.trx = 0;
          s.tryy = 0;
          startLoop();
        }
      }
    }, { passive: true });
    document.addEventListener("pointerleave", function () {
      springs.forEach(function (s) {
        s.trx = 0;
        s.tryy = 0;
      });
      if (springs.size) startLoop();
    }, { passive: true });
  }

  /* ------------------------------------------------------------
     3. 分段控件滑动玻璃指示器
     ------------------------------------------------------------ */
  var PILL_HOST_SELECTOR = ".tabs, .shelf-filters, .video-top-nav";
  var ACTIVE_BTN_SELECTOR =
    ".on, .is-on, .primary, [aria-selected=\"true\"], [aria-current=\"page\"]";

  var hostConfigs = [];
  var scheduler = null;
  function scheduleUpdate(host) {
    if (host._lgPending) return;
    host._lgPending = true;
    queueMicrotask(function () {
      host._lgPending = false;
      updatePillIndicator(host);
    });
  }

  function findActiveButton(host) {
    var buttons = Array.prototype.filter.call(host.children, function (el) {
      return el.tagName === "BUTTON";
    });
    for (var i = 0; i < buttons.length; i++) {
      var b = buttons[i];
      if (b.hidden) continue;
      if (b.matches(ACTIVE_BTN_SELECTOR)) return b;
    }
    return null;
  }

  function updatePillIndicator(host) {
    var ind = host._lgInd;
    if (!ind) return;
    if (!host.isConnected || host.offsetParent === null) {
      ind.classList.remove("is-ready");
      return;
    }
    var active = findActiveButton(host);
    if (!active) {
      ind.classList.remove("is-ready");
      return;
    }
    var x = active.offsetLeft;
    var y = active.offsetTop;
    var w = active.offsetWidth;
    var h = active.offsetHeight;
    if (!w || !h) {
      ind.classList.remove("is-ready");
      return;
    }
    var first = !ind.classList.contains("is-ready");
    if (first) {
      ind.style.transition = "none";
    }
    ind.style.width = w + "px";
    ind.style.height = h + "px";
    ind.style.transform = "translate3d(" + x + "px, " + y + "px, 0)";
    if (first) {
      // 强制回流后恢复弹簧过渡，避免首次定位从左上角滑入
      void ind.offsetWidth;
      ind.style.transition = "";
    }
    ind.classList.add("is-ready");
  }

  function setupPillHost(host) {
    if (host.dataset.lgPill === "1") return;
    host.dataset.lgPill = "1";
    host.classList.add("lg-pill-host");
    var ind = document.createElement("span");
    ind.className = "lg-pill-indicator";
    ind.setAttribute("aria-hidden", "true");
    host.appendChild(ind);
    host._lgInd = ind;

    if (window.ResizeObserver) {
      var ro = new ResizeObserver(function () {
        scheduleUpdate(host);
      });
      ro.observe(host);
      host._lgRO = ro;
    }
    if (window.MutationObserver) {
      var mo = new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          var m = muts[i];
          if (m.type === "attributes") {
            if (m.target === host || m.target === ind) continue;
            scheduleUpdate(host);
            return;
          }
          if (m.type === "childList") {
            var onlyIndicator = true;
            for (var j = 0; j < m.addedNodes.length; j++) {
              if (m.addedNodes[j] !== ind) onlyIndicator = false;
            }
            for (var k = 0; k < m.removedNodes.length; k++) {
              if (m.removedNodes[k] !== ind) onlyIndicator = false;
            }
            if (onlyIndicator) continue;
            scheduleUpdate(host);
            return;
          }
        }
      });
      mo.observe(host, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class", "aria-selected", "aria-current", "hidden"]
      });
      host._lgMO = mo;
    }
    host.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("button") : null;
      if (!btn || !host.contains(btn)) return;
      // 等待业务侧更新 class/aria 状态
      setTimeout(function () {
        scheduleUpdate(host);
        host.classList.remove("is-jelly");
        void host.offsetWidth;
        host.classList.add("is-jelly");
      }, 0);
      setTimeout(function () {
        host.classList.remove("is-jelly");
      }, 560);
    });
    window.addEventListener("resize", function () {
      scheduleUpdate(host);
    }, { passive: true });
    scheduleUpdate(host);
  }

  function initPillHosts() {
    var hosts = document.querySelectorAll(PILL_HOST_SELECTOR);
    for (var i = 0; i < hosts.length; i++) setupPillHost(hosts[i]);
    // 兜底：动态插入的分段控件（如新弹框/页面）也能自动接入
    if (window.MutationObserver) {
      var bodyObserver = new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          var added = muts[i].addedNodes;
          for (var j = 0; j < added.length; j++) {
            var node = added[j];
            if (node.nodeType !== 1) continue;
            if (node.matches && node.matches(PILL_HOST_SELECTOR)) setupPillHost(node);
            if (node.querySelectorAll) {
              var nested = node.querySelectorAll(PILL_HOST_SELECTOR);
              for (var k = 0; k < nested.length; k++) setupPillHost(nested[k]);
            }
          }
        }
      });
      bodyObserver.observe(document.body, { childList: true, subtree: true });
    }
  }

  /* ------------------------------------------------------------
     启动
     ------------------------------------------------------------ */
  function boot() {
    if (document.body) {
      initAurora();
      initPointerPhysics();
      initPillHosts();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
