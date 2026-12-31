import {rankVisuals, setRankMedal} from "../academy/static/assets/rank-medal.js";

const gallery = document.querySelector("#gallery");
for (const name of Object.keys(rankVisuals)) {
  const figure = document.createElement("figure");
  figure.className = "surface";
  const image = document.createElement("img");
  image.className = "rank-medal";
  const label = document.createElement("figcaption");
  const thumbnail = new Image(36, 36);
  thumbnail.alt = "";
  label.append(thumbnail, name);
  figure.append(image, label);
  gallery.append(figure);
  setRankMedal(image, {name}, name === "ROOT" ? "88000" : "0");
  thumbnail.src = image.src;
}
