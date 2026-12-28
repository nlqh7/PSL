// 整窗壁纸局部水波微动（WebGL1）+ 白天/黑夜双纹理平滑叠化：
// 水面区域做极轻微 UV 位移与反光粼动；昼夜切换时两张同比例纹理按 uMix 叠化，水波纹与位置不断帧。
// 不影响任何 DOM 卡片与按钮清晰度；静态壁纸始终垫底，WebGL 不可用时回退到 CSS body/body::before 双层淡入淡出。
const VERT_SRC = `
attribute vec2 aPos;
varying vec2 vUv;
void main() {
  vUv = vec2(aPos.x * 0.5 + 0.5, 0.5 - aPos.y * 0.5);
  gl_Position = vec4(aPos, 0.0, 1.0);
}
`;

const FRAG_SRC = `
precision highp float;
varying vec2 vUv;
uniform sampler2D uTex;
uniform sampler2D uTexNight;
uniform sampler2D uMask;
uniform vec2 uRes;
uniform vec2 uImg;
uniform float uTime;
uniform float uStrength;
uniform float uMix;

vec2 coverUv(vec2 screenUv) {
  float scale = max(uRes.x / uImg.x, uRes.y / uImg.y);
  vec2 drawn = uImg * scale;
  vec2 offset = (uRes - drawn) * 0.5;
  return (screenUv * uRes - offset) / drawn;
}

void main() {
  vec2 uv = coverUv(vUv);
  float m = texture2D(uMask, uv).r * uStrength;
  vec2 suv = clamp(uv, 0.0005, 0.9995);
  float glint = 0.0;
  if (m >= 0.003) {
    float t = uTime;
    float depth = clamp((uv.y - 0.60) / 0.40, 0.0, 1.0);
    float persp = 0.45 + depth * 0.85;

    float p1 = uv.x * 150.0 + t * 1.45 + sin(uv.y * 90.0 - t * 0.9) * 1.4;
    float p2 = uv.y * 260.0 - t * 1.85 + uv.x * 70.0;
    float p3 = (uv.x * 0.7 + uv.y) * 190.0 + t * 1.15;

    // 只做亚像素级位移采样，不做额外模糊，保留高清底图锐利度
    float dx = (sin(p1) * 0.55 + sin(p3) * 0.45) * 0.00070 * m * persp;
    float dy = (cos(p2) * 0.65 + cos(p1 * 0.7) * 0.35) * 0.00095 * m * persp;
    suv = vec2(clamp(uv.x + dx, 0.0005, 0.9995), clamp(uv.y + dy, 0.0005, 0.9995));
    glint = (cos(p1) * 0.5 + cos(p2) * 0.5) * 0.022 * m;
  }
  vec3 col = mix(texture2D(uTex, suv).rgb, texture2D(uTexNight, suv).rgb, uMix);
  col += glint;
  gl_FragColor = vec4(col, 1.0);
}
`;

function compileShader(gl, type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(s);
    gl.deleteShader(s);
    throw new Error('shader compile failed: ' + log);
  }
  return s;
}

function createProgram(gl, vs, fs) {
  const p = gl.createProgram();
  const a = compileShader(gl, gl.VERTEX_SHADER, vs);
  const b = compileShader(gl, gl.FRAGMENT_SHADER, fs);
  gl.attachShader(p, a);
  gl.attachShader(p, b);
  gl.linkProgram(p);
  gl.deleteShader(a);
  gl.deleteShader(b);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
    throw new Error('program link failed: ' + gl.getProgramInfoLog(p));
  }
  return p;
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = () => reject(new Error('image load failed: ' + src));
    im.src = src;
  });
}

function easeInOutCubic(p) {
  return p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
}

export async function initLiveBg(opts = {}) {
  const reducedMq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  const reduced = !!(reducedMq && reducedMq.matches);
  if (reduced && !opts.force) return null;
  if (document.getElementById('v7-live-bg')) return window.__mcscBgLive || null;

  const canvas = document.createElement('canvas');
  canvas.id = 'v7-live-bg';
  canvas.setAttribute('aria-hidden', 'true');
  canvas.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:0;pointer-events:none;display:block;opacity:0;transition:opacity .6s ease;';

  const gl = canvas.getContext('webgl', {
    alpha: false, antialias: false, depth: false, stencil: false,
    preserveDrawingBuffer: false, powerPreference: 'low-power',
  });
  if (!gl) return null;

  let prog, uLoc, tex, nightTex, maskTex, maskArr, maskW, maskH, buf;
  try {
    prog = createProgram(gl, VERT_SRC, FRAG_SRC);
  } catch (e) {
    console.warn('[live-bg] shader init skipped:', e.message);
    return null;
  }

  const app = document.querySelector('.gf-app');
  if (app) app.parentNode.insertBefore(canvas, app);
  else document.body.insertBefore(canvas, document.body.firstChild);

  tex = gl.createTexture();
  nightTex = gl.createTexture();
  maskTex = gl.createTexture();
  buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);

  gl.useProgram(prog);
  const aPos = gl.getAttribLocation(prog, 'aPos');
  gl.enableVertexAttribArray(aPos);
  gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

  uLoc = {
    uTex: gl.getUniformLocation(prog, 'uTex'),
    uTexNight: gl.getUniformLocation(prog, 'uTexNight'),
    uMask: gl.getUniformLocation(prog, 'uMask'),
    uRes: gl.getUniformLocation(prog, 'uRes'),
    uImg: gl.getUniformLocation(prog, 'uImg'),
    uTime: gl.getUniformLocation(prog, 'uTime'),
    uStrength: gl.getUniformLocation(prog, 'uStrength'),
    uMix: gl.getUniformLocation(prog, 'uMix'),
  };

  let strength = typeof opts.strength === 'number' ? opts.strength : 1.0;
  let imgW = 0, imgH = 0, ready = false, nightReady = false, disposed = false, rafId = 0, lastDraw = 0;
  const FPS_INTERVAL = 1000 / 30;
  const MIX_DURATION = 700;
  const startTs = performance.now();
  const prefersReduced = () => !!(reducedMq && reducedMq.matches);

  // 初始叠化系数与当前主题同步（冷启动直接落在对应壁纸，绝不先闪另一张图）
  let mixCur = document.documentElement.getAttribute('data-theme') === 'dark' ? 1 : 0;
  let mixFrom = mixCur, mixTarget = mixCur, mixStart = 0;

  function setTheme(theme) {
    const target = theme === 'dark' ? 1 : 0;
    if (prefersReduced()) {
      mixCur = mixFrom = mixTarget = target;
      if (ready) drawAt((performance.now() - startTs) / 1000);
      return;
    }
    if (target === mixTarget) return;
    mixFrom = mixCur;
    mixTarget = target;
    mixStart = performance.now();
  }

  function resize() {
    // 限制最高渲染分辨率到壁纸原生宽度 3840，兼顾高分屏锐利度与 GPU 开销
    const dpr = Math.min(window.devicePixelRatio || 1, Math.max(1, 3840 / Math.max(1, window.innerWidth)));
    const w = Math.max(2, Math.round(window.innerWidth * dpr));
    const h = Math.max(2, Math.round(window.innerHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      gl.viewport(0, 0, w, h);
    }
  }

  function drawAt(tSec) {
    if (disposed) return;
    resize();
    gl.useProgram(prog);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.uniform1i(uLoc.uTex, 0);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, maskTex);
    gl.uniform1i(uLoc.uMask, 1);
    gl.activeTexture(gl.TEXTURE2);
    gl.bindTexture(gl.TEXTURE_2D, nightTex);
    gl.uniform1i(uLoc.uTexNight, 2);
    gl.uniform2f(uLoc.uRes, canvas.width, canvas.height);
    gl.uniform2f(uLoc.uImg, imgW, imgH);
    gl.uniform1f(uLoc.uTime, tSec);
    gl.uniform1f(uLoc.uStrength, strength);
    gl.uniform1f(uLoc.uMix, mixCur);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function loop(now) {
    if (disposed) return;
    rafId = requestAnimationFrame(loop);
    if (!ready || document.hidden) return;
    // 昼夜叠化进行中：全速平滑推进 uMix（跨页切换也保证在 700ms 内干净收尾）
    if (mixCur !== mixTarget) {
      const p = Math.min(1, Math.max(0, (now - mixStart) / MIX_DURATION));
      mixCur = mixFrom + (mixTarget - mixFrom) * easeInOutCubic(p);
      if (p >= 1) mixCur = mixTarget;
      drawAt((now - startTs) / 1000);
      return;
    }
    if (now - lastDraw < FPS_INTERVAL) return;
    lastDraw = now;
    drawAt((now - startTs) / 1000);
  }

  canvas.addEventListener('webglcontextlost', (e) => {
    e.preventDefault();
    canvas.style.opacity = '0';
  });
  canvas.addEventListener('webglcontextrestored', () => {
    // 上下文恢复后直接回到静态高清壁纸，避免重复建纹理造成泄漏
    canvas.style.opacity = '0';
  });

  window.addEventListener('resize', () => { if (ready && !disposed) drawAt((performance.now() - startTs) / 1000); });

  const themeObs = new MutationObserver(() => {
    setTheme(document.documentElement.getAttribute('data-theme'));
  });
  themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function uploadTex(target, unit, image) {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, target);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, image);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  }

  // 采样遮罩灰度到 JS，用于确定性像素对比验收
  async function prepare() {
    const [im, nIm, mIm] = await Promise.all([
      loadImage('/static/launch-bg-hd.jpg'),
      loadImage('/static/launch-bg-night.jpg').catch(() => null),
      loadImage('/static/water-mask.png'),
    ]);
    if (disposed) return;
    imgW = im.naturalWidth; imgH = im.naturalHeight;

    uploadTex(tex, 0, im);
    // 夜景纹理万一加载失败则退回白天纹理，叠加 CSS body::before 夜景兜底，不会出现黑屏
    uploadTex(nightTex, 2, nIm || im);
    nightReady = !!nIm;

    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, maskTex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, gl.LUMINANCE, gl.UNSIGNED_BYTE, mIm);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

    const c2 = document.createElement('canvas');
    c2.width = mIm.naturalWidth; c2.height = mIm.naturalHeight;
    const ctx2 = c2.getContext('2d');
    ctx2.drawImage(mIm, 0, 0);
    const d = ctx2.getImageData(0, 0, c2.width, c2.height).data;
    maskW = c2.width; maskH = c2.height;
    maskArr = new Uint8Array(maskW * maskH);
    for (let i = 0; i < maskArr.length; i++) maskArr[i] = d[i * 4];

    ready = true;
    // 如果图片异步加载期间主题变过，按最新主题对齐或平滑切过去
    const nowDark = document.documentElement.getAttribute('data-theme') === 'dark';
    const want = nowDark ? 1 : 0;
    if (want !== mixCur) setTheme(nowDark ? 'dark' : 'light');
    drawAt(0);
    canvas.style.opacity = '1';
    rafId = requestAnimationFrame(loop);
  }

  // 对比两个时刻画面：返回水面区域与陆地/天空区域的平均绝对像素差
  function compareTimes(tA, tB) {
    if (!ready) throw new Error('live-bg not ready');
    const w = canvas.width, h = canvas.height;
    const bufA = new Uint8Array(w * h * 4);
    const bufB = new Uint8Array(w * h * 4);
    drawAt(tA);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, bufA);
    drawAt(tB);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, bufB);

    // readPixels 行序自下而上，转换为自上而下的 uv 坐标查遮罩
    let waterSum = 0, waterCnt = 0, landSum = 0, landCnt = 0;
    const step = 4;
    for (let py = 0; py < h; py += step) {
      const topY = h - 1 - py;
      const my = Math.min(maskH - 1, Math.floor((topY / h) * maskH));
      for (let px = 0; px < w; px += step) {
        const mx = Math.min(maskW - 1, Math.floor((px / w) * maskW));
        const m = maskArr[my * maskW + mx] / 255;
        const idx = (py * w + px) * 4;
        const diff = (Math.abs(bufA[idx] - bufB[idx]) + Math.abs(bufA[idx + 1] - bufB[idx + 1]) + Math.abs(bufA[idx + 2] - bufB[idx + 2])) / 3;
        if (m > 0.65) { waterSum += diff; waterCnt++; }
        else if (m < 0.01) { landSum += diff; landCnt++; }
      }
    }
    drawAt((performance.now() - startTs) / 1000);
    return { width: w, height: h, waterMeanDiff: waterSum / Math.max(1, waterCnt), landMeanDiff: landSum / Math.max(1, landCnt) };
  }

  window.__mcscBgLive = {
    isReady: () => ready,
    nightLoaded: () => nightReady,
    getMix: () => mixCur,
    setTheme,
    setMix: (v) => { mixCur = mixFrom = mixTarget = Math.max(0, Math.min(1, Number(v) || 0)); if (ready) drawAt((performance.now() - startTs) / 1000); },
    setStrength: (v) => { strength = Math.max(0, Math.min(2, Number(v) || 0)); if (ready) drawAt((performance.now() - startTs) / 1000); },
    compareTimes,
    pause: () => { cancelAnimationFrame(rafId); },
    resume: () => { cancelAnimationFrame(rafId); rafId = requestAnimationFrame(loop); },
    dispose: () => { disposed = true; themeObs.disconnect(); cancelAnimationFrame(rafId); canvas.remove(); },
  };

  try {
    await prepare();
    return window.__mcscBgLive;
  } catch (e) {
    console.warn('[live-bg] disabled, using static HD wallpaper:', e.message);
    themeObs.disconnect();
    canvas.remove();
    return null;
  }
}
