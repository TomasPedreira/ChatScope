"use strict";
export const $ = (id) => document.getElementById(id);
export const formatNumber = (n) => new Intl.NumberFormat("pt-PT").format(n);
export const formatMediaTime = (seconds) => {
  const n = Math.max(0, Math.floor(seconds || 0));
  const parts = [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60];
  return (parts[0] ? parts : parts.slice(1))
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
};
let toastTimer;
export function formatClipTimestamp(seconds) {
  if (!Number.isFinite(seconds)||seconds<0)return '—';
  let remainder=Math.floor(seconds*1000+.5);
  const hours=Math.floor(remainder/3600000);remainder%=3600000;
  const minutes=Math.floor(remainder/60000);remainder%=60000;
  const wholeSeconds=Math.floor(remainder/1000),milliseconds=remainder%1000;
  return [hours,minutes,wholeSeconds].map(n=>String(n).padStart(2,'0')).join(':')+'.'+String(milliseconds).padStart(3,'0');
}
export const chronologicalMoments=items=>[...(items||[])].sort((a,b)=>a.start-b.start||a.end-b.end);
export function showToast(message) {
  $("toast").textContent = message;
  $("toast").classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.add("hidden"), 9000);
}
export function createTextElement(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = value;
  return node;
}
