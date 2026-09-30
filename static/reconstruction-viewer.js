import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const BACKGROUND = 0x050807;
const VIEW_YAW = { front: 0, left: 40, right: -40, top: 0, reset: 0 };

let renderer;
let scene;
let camera;
let controls;
let root;
let frameId = 0;
let host;
let fittedDistance = 2.4;
let modelRadius = 1;
let textureAvailable = false;
let desired = null;

function mount(element) {
    destroy();
    host = element;
    host.replaceChildren();
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-label", "Interactive reconstructed face");
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.display = "block";
    host.appendChild(canvas);
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(BACKGROUND, 1);
    scene = new THREE.Scene();
    scene.background = new THREE.Color(BACKGROUND);
    camera = new THREE.PerspectiveCamera(35, 1, 0.05, 50);
    controls = new OrbitControls(camera, canvas);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.enablePan = false;
    scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const key = new THREE.DirectionalLight(0xffffff, 0.55);
    key.position.set(1.2, 1.4, 1.6);
    scene.add(key);
    const fill = new THREE.DirectionalLight(0xdde8e2, 0.28);
    fill.position.set(-1.4, 0.4, -0.8);
    scene.add(fill);
    const grid = new THREE.GridHelper(4, 8, 0x1d3b2c, 0x14241c);
    grid.position.y = -1.05;
    scene.add(grid);
    resize();
    window.addEventListener("resize", resize);
    frameId = requestAnimationFrame(tick);
}

function loadBuffer(buffer) {
    return new Promise((resolve, reject) => {
        const loader = new GLTFLoader();
        loader.parse(buffer, "", (gltf) => {
            if (root) scene.remove(root);
            root = gltf.scene;
            textureAvailable = false;
            root.traverse((node) => {
                if (!node.isMesh) return;
                node.geometry.computeVertexNormals();
                const source = Array.isArray(node.material) ? node.material[0] : node.material;
                const map = source && source.map ? source.map : null;
                if (map) textureAvailable = true;
                node.userData.baseMap = map;
                node.material = new THREE.MeshStandardMaterial({
                    map,
                    color: map ? 0xffffff : 0xb7c4bc,
                    roughness: 0.8,
                    metalness: 0,
                    side: THREE.DoubleSide,
                });
            });
            fit(root);
            scene.add(root);
            setMode(textureAvailable ? "textured" : "mesh");
            setView("front");
            resolve({ textureAvailable });
        }, reject);
    });
}

function fit(object) {
    const box = new THREE.Box3().setFromObject(object);
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    object.position.sub(center);
    modelRadius = Math.max(size.x, size.y, size.z, 0.2) * 0.5;
    const fov = THREE.MathUtils.degToRad(camera.fov);
    fittedDistance = (modelRadius / Math.tan(fov / 2)) * 1.45;
    camera.near = Math.max(0.02, modelRadius * 0.05);
    camera.far = fittedDistance * 12;
    controls.minDistance = modelRadius * 1.35;
    controls.maxDistance = fittedDistance * 3.2;
    controls.target.set(0, 0, 0);
    const grid = scene.children.find((child) => child.isGridHelper);
    if (grid) grid.position.y = -modelRadius * 1.05;
}

function setMode(mode) {
    if (!root) return;
    root.traverse((node) => {
        if (!node.isMesh) return;
        const map = node.userData.baseMap || null;
        if (mode === "normals") {
            node.material = new THREE.MeshNormalMaterial({ side: THREE.DoubleSide });
            return;
        }
        if (mode === "wireframe") {
            node.material = new THREE.MeshBasicMaterial({
                color: 0x8fd9b4,
                wireframe: true,
                side: THREE.DoubleSide,
            });
            return;
        }
        node.material = new THREE.MeshStandardMaterial({
            map: mode === "textured" && map ? map : null,
            color: mode === "textured" && map ? 0xffffff : 0xb7c4bc,
            roughness: 0.82,
            metalness: 0,
            wireframe: false,
            side: THREE.DoubleSide,
        });
    });
}

function setView(name) {
    if (!camera || !controls) return;
    const yaw = THREE.MathUtils.degToRad(VIEW_YAW[name] ?? 0);
    const pitch = name === "top" ? 1.05 : 0.12;
    const distance = name === "reset" ? fittedDistance : fittedDistance;
    desired = new THREE.Vector3(
        Math.sin(yaw) * Math.cos(pitch) * distance,
        Math.sin(pitch) * distance,
        Math.cos(yaw) * Math.cos(pitch) * distance,
    );
    controls.target.set(0, modelRadius * 0.05, 0);
}

function tick() {
    frameId = requestAnimationFrame(tick);
    if (!renderer) return;
    if (desired) {
        camera.position.lerp(desired, 0.18);
        if (camera.position.distanceTo(desired) < 0.01) desired = null;
    }
    controls.update();
    const offset = camera.position.clone().sub(controls.target);
    const min = controls.minDistance;
    if (offset.length() < min) {
        camera.position.copy(controls.target).add(offset.normalize().multiplyScalar(min));
    }
    renderer.render(scene, camera);
}

function resize() {
    if (!renderer || !host || !camera) return;
    const width = Math.max(host.clientWidth, 280);
    const height = Math.max(host.clientHeight, 280);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
}

function destroy() {
    if (frameId) cancelAnimationFrame(frameId);
    frameId = 0;
    window.removeEventListener("resize", resize);
    if (controls) controls.dispose();
    if (renderer) renderer.dispose();
    renderer = null;
    scene = null;
    camera = null;
    controls = null;
    root = null;
    host = null;
}

window.EvidenceReconstruction = {
    mount,
    loadBuffer,
    setMode,
    setView,
    destroy,
    textureReady: () => textureAvailable,
};
