// Shared mini scene: used by the site's 3D viewer and by the still/video renderer.
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { toCreasedNormals } from 'three/examples/jsm/utils/BufferGeometryUtils.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';

export const EYE_Y = 100.4;
const SILVER = { color: 0xb9bcc0, roughness: 0.42, metalness: 0.55 };
const BLACK = { color: 0x0b0b0d, roughness: 0.38, metalness: 0.0 };
const GREY = { color: 0x4a4d52, roughness: 0.65, metalness: 0.05 };
const HIDDEN = { color: 0x2f6fb4, roughness: 0.6, metalness: 0.0 };
export const PARTS = {
  shell: { mat: SILVER, z: 0, label: 'Shell' },
  faceplate: { mat: BLACK, z: 62, label: 'Faceplate' },
  eyering: { mat: SILVER, z: 118, label: 'Eye ring' },
  grill: { mat: GREY, z: 62, label: 'Grill' },
  dome: { z: 92, label: '2 in dome' },
  display: { z: 24, label: 'Display' },
  holder: { mat: HIDDEN, z: -34, label: 'Display holder' },
  camclip: { mat: HIDDEN, z: -52, label: 'Camera clip' },
  camcradle: { mat: HIDDEN, z: -72, label: 'Camera strap' },
  camera: { z: -30, label: 'XIAO camera' },
  speaker: { z: -44, label: 'Speaker' },
  backplate: { mat: GREY, z: -110, label: 'Backplate' },
  stand: { mat: GREY, z: 0, label: 'Stand' },
};

export function eyeTexture(size = 512) {
  const c = document.createElement('canvas');
  c.width = c.height = size;
  const g = c.getContext('2d');
  const h = size / 2;
  const r = g.createRadialGradient(h, h, 0, h, h, h);
  for (const [s, col] of [[0, '#fff7cf'], [0.05, '#ffd76a'], [0.1, '#ff6a1c'], [0.2, '#f0180c'], [0.42, '#a80606'], [0.7, '#4a0202'], [0.92, '#0c0000'], [1, '#000']]) r.addColorStop(s, col);
  g.fillStyle = r;
  g.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function labelTexture() {
  const c = document.createElement('canvas');
  c.width = 1024; c.height = 198;
  const g = c.getContext('2d');
  g.fillStyle = '#5c9eda'; g.fillRect(0, 0, 1024, 198);
  g.fillStyle = '#060606'; g.fillRect(540, 7, 477, 184);
  g.strokeStyle = '#fff'; g.lineWidth = 4.5; g.font = '600 132px "IBM Plex Sans Condensed","Arial Narrow",Arial';
  g.textBaseline = 'middle';
  g.textAlign = 'right'; g.strokeText('HAL', 520, 104);
  g.textAlign = 'left'; g.strokeText('9000', 562, 104);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 8;
  return t;
}

export async function buildMini(url) {
  const root = new THREE.Group();
  const gltf = await new GLTFLoader().loadAsync(url);
  const parts = {};
  gltf.scene.traverse((o) => {
    if (!o.isMesh) return;
    const name = Object.keys(PARTS).find((k) => o.name.startsWith(k) || o.parent?.name.startsWith(k));
    if (!name) return;
    const geo = toCreasedNormals(o.geometry, 0.6);
    const m = new THREE.Mesh(geo, new THREE.MeshStandardMaterial(PARTS[name].mat));
    m.castShadow = m.receiveShadow = true;
    parts[name] = m;
  });
  const dome = new THREE.Mesh(
    new THREE.SphereGeometry(24.6, 64, 32, 0, Math.PI * 2, 0, Math.PI / 2),
    new THREE.MeshPhysicalMaterial({ color: 0xffffff, transparent: true, opacity: 0.24, roughness: 0.03, metalness: 0, clearcoat: 1, envMapIntensity: 2.2, depthWrite: false }),
  );
  dome.rotation.x = -Math.PI / 2;
  dome.position.set(0, EYE_Y, 2);
  parts.dome = dome;
  const display = new THREE.Group();
  const body = new THREE.Mesh(new THREE.CylinderGeometry(24.4, 24.4, 6, 64), new THREE.MeshStandardMaterial({ color: 0x101012, roughness: 0.4 }));
  body.rotation.x = Math.PI / 2; body.position.z = 3.1;
  const glass = new THREE.Mesh(new THREE.CircleGeometry(24, 64), new THREE.MeshBasicMaterial({ map: eyeTexture(), toneMapped: false }));
  glass.rotation.y = Math.PI;
  display.add(body, glass);
  display.position.set(0, EYE_Y, 5.2);
  parts.display = display;
  const speaker = new THREE.Group();
  const box = new THREE.Mesh(new THREE.BoxGeometry(28, 31, 16), new THREE.MeshStandardMaterial({ color: 0x1b1b1d, roughness: 0.6 }));
  const tab = new THREE.Mesh(new THREE.BoxGeometry(46, 8, 3), box.material);
  box.position.z = 8; tab.position.z = 8;
  speaker.add(box, tab);
  speaker.position.set(0, 25.5, 3.4);
  parts.speaker = speaker;
  // Stand-in for the XIAO ESP32S3 Sense, tilted with its pocket.
  const camera = new THREE.Group();
  const pcb = new THREE.Mesh(new THREE.BoxGeometry(17.8, 21, 1.2), new THREE.MeshStandardMaterial({ color: 0x14532d, roughness: 0.5 }));
  const can = new THREE.Mesh(new THREE.BoxGeometry(11, 10, 2.4), new THREE.MeshStandardMaterial({ color: 0xc7c9cc, roughness: 0.3, metalness: 0.7 }));
  const head = new THREE.Mesh(new THREE.BoxGeometry(8, 8, 4), new THREE.MeshStandardMaterial({ color: 0x17171a, roughness: 0.4 }));
  const lens = new THREE.Mesh(new THREE.CylinderGeometry(3, 3, 3, 32), head.material);
  const usb = new THREE.Mesh(new THREE.BoxGeometry(9, 7.4, 3.2), can.material);
  can.position.set(0, 3.5, 1.8); head.position.set(0, -6.95, -4); lens.rotation.x = Math.PI / 2; lens.position.set(0, -6.95, -7); usb.position.set(0, -8.4, 2.2);
  camera.add(pcb, can, head, lens, usb);
  camera.rotation.x = 0.35;
  camera.position.set(0, 204, 15);
  parts.camera = camera;
  const label = new THREE.Mesh(new THREE.PlaneGeometry(67.1, 13.6), new THREE.MeshStandardMaterial({ map: labelTexture(), roughness: 0.5 }));
  label.rotation.y = Math.PI;
  label.position.set(0, 240.7 - 5.35 - 6.3, 0.85);
  parts.faceplate.add(label);
  // CAD frame: front faces -Z here after the flip below; the stand has its own Z-up frame.
  const body3 = new THREE.Group();
  for (const [k, m] of Object.entries(parts)) if (k !== 'stand') body3.add(m);
  body3.rotation.y = Math.PI;
  body3.position.set(0, 6, 11.5);
  const stand = new THREE.Group();
  parts.stand.rotation.x = -Math.PI / 2;
  stand.add(parts.stand);
  root.add(body3, stand);
  const base = Object.fromEntries(Object.entries(parts).map(([k, m]) => [k, m.position.clone()]));
  const setExplode = (t) => {
    for (const [k, m] of Object.entries(parts)) {
      if (k === 'stand') { m.position.y = base[k].y - 26 * t; continue; }
      m.position.z = base[k].z - PARTS[k].z * t;
    }
  };
  return { root, parts, setExplode };
}

export function studio(renderer, scene) {
  const pm = new THREE.PMREMGenerator(renderer);
  scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = 0.45;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  const key = new THREE.DirectionalLight(0xffffff, 2.6);
  key.position.set(-220, 380, 330);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  Object.assign(key.shadow.camera, { left: -260, right: 260, top: 320, bottom: -160, near: 10, far: 1100 });
  key.shadow.bias = -0.0006;
  key.shadow.normalBias = 0.4;
  key.target.position.set(0, 110, 0);
  scene.add(key, key.target);
  const rim = new THREE.DirectionalLight(0xbfd4ff, 1.2);
  rim.position.set(300, 200, -260);
  scene.add(rim);
}
