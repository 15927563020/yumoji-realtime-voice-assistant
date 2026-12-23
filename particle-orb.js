(function () {
  "use strict";

  const canvas = document.getElementById("orb");
  if (!canvas) return;
  const ctx = canvas.getContext("2d", { alpha: true });
  if (!ctx) return;

  const themes = {
    idle: { hue: 218, saturation: 96, lightness: 47, alpha: 0.94, speed: 0.14, pulse: 0.018, ringAlpha: 0.17 },
    listening: { hue: 174, saturation: 94, lightness: 49, alpha: 1.00, speed: 0.36, pulse: 0.080, ringAlpha: 0.25 },
    thinking: { hue: 286, saturation: 90, lightness: 50, alpha: 1.00, speed: 0.27, pulse: 0.050, ringAlpha: 0.23 },
    speaking: { hue: 18, saturation: 96, lightness: 52, alpha: 1.00, speed: 0.54, pulse: 0.115, ringAlpha: 0.28 }
  };

  let width = 0;
  let height = 0;
  let pixelRatio = 1;
  let particles = [];
  let dust = [];
  let state = "idle";
  let theme = { ...themes.idle };
  let target = { ...themes.idle };
  let animationFrame = 0;
  let lastTime = performance.now();

  function random(min, max) {
    return min + Math.random() * (max - min);
  }

  function buildParticles() {
    particles = [];
    dust = [];

    const bands = [
      { radius: 0.26, count: 108, speed: 0.72, size: 1.12, alpha: 0.66 },
      { radius: 0.37, count: 128, speed: -0.56, size: 1.16, alpha: 0.72 },
      { radius: 0.48, count: 148, speed: 0.42, size: 1.22, alpha: 0.78 },
      { radius: 0.59, count: 168, speed: -0.32, size: 1.28, alpha: 0.84 },
      { radius: 0.70, count: 188, speed: 0.24, size: 1.24, alpha: 0.88 },
      { radius: 0.80, count: 208, speed: -0.18, size: 1.18, alpha: 0.82 },
      { radius: 0.89, count: 228, speed: 0.12, size: 1.12, alpha: 0.74 },
      { radius: 0.940, count: 420, speed: -0.08, size: 1.08, alpha: 0.80 },
      { radius: 0.972, count: 520, speed: 0.06, size: 1.04, alpha: 0.86 },
      { radius: 1.00, count: 620, speed: -0.04, size: 1.00, alpha: 0.78 }
    ];

    bands.forEach((band, bandIndex) => {
      for (let index = 0; index < band.count; index += 1) {
        particles.push({
          angle: index / band.count * Math.PI * 2 + (bandIndex >= 7 ? random(-0.006, 0.006) : random(-0.018, 0.018)),
          radius: band.radius + (bandIndex >= 7 ? random(-0.004, 0.004) : random(-0.018, 0.018)),
          speed: band.speed * random(0.82, 1.18),
          size: band.size * random(0.70, 1.30),
          alpha: band.alpha * random(0.60, 1.15),
          band: bandIndex,
          signal: index % Math.max(18, Math.floor(band.count / 5)) === 0
        });
      }
    });

    for (let index = 0; index < 360; index += 1) {
      const angle = random(0, Math.PI * 2);
      const radius = random(1.04, 1.36);
      dust.push({
        angle,
        radius,
        speed: random(-0.16, 0.16),
        size: random(0.55, 1.00),
        alpha: random(0.16, 0.36),
        phase: random(0, Math.PI * 2)
      });
    }
  }

 function resize() {
   width = window.innerWidth;
   height = window.innerHeight;
    canvas.style.position = "fixed";
    canvas.style.left = "0";
    canvas.style.top = "0";
    canvas.style.right = "auto";
    canvas.style.bottom = "auto";
    canvas.style.width = "100vw";
    canvas.style.height = "100vh";
   pixelRatio = Math.min(window.devicePixelRatio || 1, 1.5);
   canvas.width = Math.round(width * pixelRatio);
   canvas.height = Math.round(height * pixelRatio);
   canvas.style.width = width + "px";
   canvas.style.height = height + "px";
   ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
   buildParticles();
 }

  function setState(nextState) {
    if (!themes[nextState]) return;
    state = nextState;
    target = { ...themes[nextState] };
  }

  function approachHue(current, next, amount) {
    const difference = ((next - current + 540) % 360) - 180;
    return (current + difference * amount + 360) % 360;
  }

  window.OrbFX = {
    setState,
    getState: function () { return state; },
    activate: function (enabled) { setState(enabled ? "listening" : "idle"); },
    setActive: function (enabled) { setState(enabled ? "listening" : "idle"); },
    setRecordState: function (enabled) {
      if (enabled) {
        state = "listening";
        target = { ...themes.listening };
      } else if (state === "listening") {
        target = { ...themes.listening, pulse: 0.045, speed: 0.25 };
      }
    }
  };

  function drawParticle(x, y, size, alpha, hue, lightness) {
    ctx.fillStyle = "hsla(" + hue + ", 92%, " + lightness + "%, " + alpha + ")";
    ctx.fillRect(x - size * 0.5, y - size * 0.5, size, size);
  }

  function draw(now) {
    const elapsed = Math.min(0.05, (now - lastTime) / 1000);
    lastTime = now;
    theme.hue = approachHue(theme.hue, target.hue, 0.075);
    theme.saturation += (target.saturation - theme.saturation) * 0.075;
    theme.lightness += (target.lightness - theme.lightness) * 0.075;
    theme.alpha += (target.alpha - theme.alpha) * 0.06;
    theme.speed += (target.speed - theme.speed) * 0.06;
    theme.pulse += (target.pulse - theme.pulse) * 0.06;
    theme.ringAlpha += (target.ringAlpha - theme.ringAlpha) * 0.06;

    ctx.clearRect(0, 0, width, height);
    const centerX = width * 0.5;
    const centerY = height * 0.51;
    const radius = Math.min(width, height) * 0.175;
    const time = now * 0.001;
    const pulse = 1 + Math.sin(time * 2.1) * theme.pulse;

    ctx.save();
    ctx.globalCompositeOperation = "source-over";

    for (let index = 1; index <= 9; index += 1) {
      const ringRadius = radius * (index / 7) * 0.985 * pulse;
      ctx.strokeStyle = "hsla(" + ((theme.hue + index * 2) % 360) + ", " + theme.saturation + "%, " + (theme.lightness + 8) + "%, " + (theme.ringAlpha * theme.alpha) + ")";
      ctx.lineWidth = 0.65;
      ctx.beginPath();
      ctx.arc(centerX, centerY, ringRadius, 0, Math.PI * 2);
      ctx.stroke();
    }

    particles.forEach(function (particle) {
      particle.angle += particle.speed * theme.speed * elapsed;
      const distance = radius * particle.radius * pulse;
      const x = centerX + Math.cos(particle.angle) * distance;
      const y = centerY + Math.sin(particle.angle) * distance;
      const bandHue = (theme.hue + particle.band * 3 + 360) % 360;
      const flicker = 0.90 + Math.sin(time * 2.4 + particle.angle * 3) * 0.10;
      const signalBoost = particle.signal ? 1.32 : 1;
      drawParticle(x, y, particle.size * signalBoost, particle.alpha * theme.alpha * flicker, bandHue, theme.lightness + particle.band * 2.6);
    });

    dust.forEach(function (particle) {
      particle.angle += particle.speed * theme.speed * elapsed;
      const distance = radius * particle.radius * pulse;
      const flicker = 0.72 + Math.sin(time * 1.5 + particle.phase) * 0.28;
      drawParticle(
        centerX + Math.cos(particle.angle) * distance,
        centerY + Math.sin(particle.angle) * distance,
        particle.size,
        particle.alpha * theme.alpha * flicker,
        (theme.hue + 8) % 360,
        theme.lightness + 4
      );
    });

    for (let index = 0; index < 18; index += 1) {
      const angle = time * 0.28 + index * 2.399;
      const distance = radius * (0.045 + (index % 5) * 0.026);
      drawParticle(
        centerX + Math.cos(angle) * distance,
        centerY + Math.sin(angle) * distance,
        0.7 + (index % 3) * 0.2,
        0.34 * theme.alpha,
        theme.hue,
        theme.lightness + 16
      );
    }

    ctx.restore();
    animationFrame = requestAnimationFrame(draw);
  }

  window.addEventListener("resize", resize, { passive: true });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      cancelAnimationFrame(animationFrame);
      animationFrame = 0;
    } else if (!animationFrame) {
      lastTime = performance.now();
      animationFrame = requestAnimationFrame(draw);
    }
  });

  resize();
  animationFrame = requestAnimationFrame(draw);
})();
