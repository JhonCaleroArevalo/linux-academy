const matte = [0, 0, 0, 0];

const sovereign = [.63 * 1.2, .79 * 1.2, .60, .77 * 1.2];
const root = [.80, .98, 0, 1].map(strength => strength * 1.5);

// Silhouette spans in the 768 px source art, excluding transparent padding.
export const rankVisuals = Object.freeze({
  Initiate: {art: "herald", silhouette: 425, intensity: matte},
  Operator: {art: "guardian", silhouette: 495, intensity: matte},
  Sentinel: {art: "crusader", silhouette: 515, intensity: matte},
  Daemon: {art: "archon", silhouette: 547, intensity: matte},
  Warden: {
    art: "legend", silhouette: 574, intensity: [.33, .50, 0, .36], seed: 7,
    aura: [.40, .10, .72], smoke: [.57, .25, .78],
    eyeColor: [.88, .18, .95],
    eyes: [[.461, .513, .393, .487], [.542, .513, .607, .482]],
  },
  Architect: {
    art: "ancient", silhouette: 611, intensity: [.48, .64, 0, .52], seed: 19,
    aura: [.24, .26, .87], smoke: [.42, .31, .84],
    eyeColor: [.33, .45, 1],
    eyes: [[.456, .531, .401, .510], [.544, .531, .599, .508]],
  },
  Sovereign: {
    art: "divine", silhouette: 689, intensity: sovereign, seed: 37,
    aura: [.17, .46, .80], smoke: [.29, .60, .93], heat: [1, .67, .18],
    embers: .68 * 1.2, base: [.5, .855], spread: .25,
    eyeColor: [.13, .67, 1],
    eyes: [[.461, .516, .388, .482], [.542, .516, .609, .487]],
  },
  ROOT: {
    art: "immortal", silhouette: 654, intensity: [root[0], root[1], .8, root[3]], seed: 61,
    aura: [.58, .035, .13], smoke: [.63, .19, .33], heat: [1, .36, .08],
    base: [.5, .881], spread: .21, embers: .27, socketEyes: true,
    eyeColor: [1, .047, .14],
    eyes: [[.443, .526, .403, .507], [.557, .526, .597, .507]],
  },
});

const rootVisual = rankVisuals.ROOT;
const chargedRoot = {
  ...rootVisual,
  intensity: [root[0], root[1], rootVisual.intensity[2] * 1.5, root[3] * 1.25],
  eyeColor: [.94, .012, .22],
  eyeCore: [1, .58, .75],
  lightning: true,
};

const motion = matchMedia("(prefers-reduced-motion: reduce)");
let effects;

export function immersiveAppearance() {
  return !document.documentElement.dataset.appearance || document.documentElement.dataset.appearance === "immersive";
}

class RankMedalVisual extends HTMLElement {
  connectedCallback() {
    if (!this.image) return;
    motion.addEventListener("change", this.sync);
    document.addEventListener("visibilitychange", this.sync);
    document.addEventListener("academy-appearance", this.observe);
    this.observe();
  }

  disconnectedCallback() {
    motion.removeEventListener("change", this.sync);
    document.removeEventListener("visibilitychange", this.sync);
    document.removeEventListener("academy-appearance", this.observe);
    this.observer?.disconnect();
    this.visible = false;
    this.stop();
  }

  setRank(image, name, mmr) {
    const charged = name === "ROOT" && BigInt(mmr) >= 100000n;
    const visual = charged ? chargedRoot : rankVisuals[name];
    if (this.visual === visual) return;
    this.stop();
    this.image = image;
    this.failed = false;
    this.dataset.rank = name;
    this.dataset.effects = charged ? "charged" : "standard";
    this.visual = visual;
    image.decoding = "async";
    image.loading = "lazy";
    image.width = 768;
    image.height = 768;
    image.src = new URL(`medal-academy-${visual.art}.webp`, import.meta.url);
    if (this.isConnected) this.observe();
  }

  observe = () => {
    this.observer?.disconnect();
    this.visible = false;
    if (!immersiveAppearance()) {
      this.stop();
      return;
    }
    if (!this.visual.intensity[0] || !window.IntersectionObserver || !window.ResizeObserver) return;
    this.observer = new IntersectionObserver(([entry]) => {
      this.visible = entry.isIntersecting && entry.intersectionRatio > 0;
      this.sync();
    });
    this.observer.observe(this);
  };

  sync = async () => {
    if (!this.visual.intensity[0] || !immersiveAppearance()) return;
    if (motion.matches || !this.visible) this.stop();
    if (!this.visible || document.hidden || motion.matches) {
      this.renderer?.pause();
      return;
    }
    if (this.renderer) {
      this.renderer.resume();
      return;
    }
    if (this.failed || this.pending) return;
    const ticket = Symbol();
    this.pending = ticket;
    try {
      const image = this.image;
      const visual = this.visual;
      await image.decode();
      if (!this.canStart(ticket)) return;
      effects ??= import("./rank-vfx.js");
      const {renderMedal} = await effects;
      if (!this.canStart(ticket)) return;
      this.renderer = renderMedal(this, image, visual, this.preferCanvas, () => {
        this.preferCanvas = true;
      });
      this.failed = !this.renderer;
      this.renderer?.resume();
    } catch {
      if (this.pending === ticket) this.failed = true;
    } finally {
      if (this.pending === ticket) this.pending = null;
    }
  };

  canStart(ticket) {
    return this.pending === ticket && this.isConnected && this.visible && !document.hidden && !motion.matches && immersiveAppearance();
  }

  stop() {
    this.pending = null;
    this.renderer?.destroy();
    this.renderer = null;
  }
}

customElements.define("rank-medal-visual", RankMedalVisual);

export function setRankMedal(image, rank, mmr, label = `${rank.name} medal`) {
  if (!Object.hasOwn(rankVisuals, rank.name)) return;
  let visual = image.parentElement;
  if (!(visual instanceof RankMedalVisual)) {
    visual = document.createElement("rank-medal-visual");
    visual.setRank(image, rank.name, mmr);
    image.replaceWith(visual);
    visual.append(image);
  }
  visual.setRank(image, rank.name, mmr);
  image.alt = label;
  image.hidden = false;
}
