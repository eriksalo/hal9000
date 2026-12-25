import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { buildMini, studio } from '../../tools/render/scene.js';

export async function mount(stage, slider) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  studio(renderer, scene);
  const mini = await buildMini('/models/mini.glb');
  scene.add(mini.root);
  const camera = new THREE.PerspectiveCamera(28, 1, 10, 5000);
  camera.position.set(-690, 300, 420);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 112, 0);
  controls.enablePan = false; controls.minDistance = 250; controls.maxDistance = 1300;
  const draw = () => renderer.render(scene, camera);
  const explode = () => { mini.setExplode(Number(slider.value) / 100); draw(); };
  slider.addEventListener('input', explode);
  controls.addEventListener('change', draw);
  stage.replaceChildren(renderer.domElement);
  renderer.domElement.setAttribute('aria-label', '3D model of the mini. Drag to turn, scroll to zoom.');
  const fit = () => { const { clientWidth: w, clientHeight: h } = stage; renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); draw(); };
  new ResizeObserver(fit).observe(stage);
  controls.update(); explode(); fit();
}
