export interface Part {
  id: string;
  name: string;
  why: string;
  price: number;
  /** `listed` = read from the linked shop page on PRICES_CHECKED; `estimate` = a typical price, not checked. */
  basis: 'listed' | 'estimate';
  url?: string;
  shop?: string;
  optional?: boolean;
  group: string;
}

export const PRICES_CHECKED = '25 December 2026';

export const fullsize: Part[] = [
  { id: 'pi5', group: 'Computer', name: 'Raspberry Pi 5, 8 GB', why: 'Runs the wake word, face recognition, memory and the conversation. 4 GB is the least to try.', price: 175, basis: 'listed', shop: 'PiShop', url: 'https://www.pishop.us/product/raspberry-pi-5-8gb/' },
  { id: 'psu', group: 'Computer', name: '27 W USB-C supply, 5 V at 5 A', why: 'Must deliver 5 A at 5 V. Phone and laptop chargers stop at 3 A and HAL browns out.', price: 11.95, basis: 'listed', shop: 'PiShop', url: 'https://www.pishop.us/product/usb-c-pd-power-supply-for-raspberry-pi-5-27w-etl-listed/' },
  { id: 'sd', group: 'Computer', name: 'microSD card, 64 GB', why: 'Raspberry Pi OS, 64-bit.', price: 12, basis: 'estimate' },
  { id: 'cooler', group: 'Computer', name: 'Pi 5 cooler or heatsink', why: 'The case is closed and HAL runs all day.', price: 6, basis: 'estimate' },
  { id: 'display', group: 'Eye', name: 'VIEWE 2.1 in round knob display', why: 'Model UEDX48480021-MD80E, 480 × 480, with its own ESP32-S3. The firmware is written for this board.', price: 45, basis: 'estimate', shop: 'VIEWE', url: 'https://viewedisplay.com/' },
  { id: 'dome', group: 'Eye', name: 'Clear dome to cover the display', why: 'Turns a flat screen into a lens. Measure your display ring before ordering.', price: 8, basis: 'estimate' },
  { id: 'mic', group: 'Ears, voice and sight', name: 'ReSpeaker XVF3800 with case', why: 'Four microphones, echo cancellation in hardware, and the amplifier for the speaker.', price: 53.91, basis: 'listed', shop: 'Seeed', url: 'https://www.seeedstudio.com/ReSpeaker-XVF3800-USB-4-Mic-Array-With-Case-p-6490.html' },
  { id: 'speaker', group: 'Ears, voice and sight', name: 'Visaton SC 5.9 ND speaker, 4 Ω', why: 'Four ohms suits the amplifier on the microphone board.', price: 15, basis: 'estimate', shop: 'DigiKey', url: 'https://www.digikey.com/en/products/detail/visaton-gmbh-co-kg/SC-5-9-ND-4-OHM/9842407' },
  { id: 'camera', group: 'Ears, voice and sight', name: 'Pi Camera with OV5647 sensor', why: 'The small 5 MP module sits behind the pinhole.', price: 10, basis: 'estimate' },
  { id: 'csi', group: 'Ears, voice and sight', name: 'Pi 5 camera cable, 22-pin to 15-pin', why: 'The Pi 5 has the narrow connector. Buy two: a bad ribbon is the usual camera fault.', price: 4, basis: 'estimate' },
  { id: 'kit', group: 'Body', name: 'Moebius HAL 9000 1:1 kit (2001-5)', why: 'The body and the nameplate decal. You can print the body instead.', price: 43.34, basis: 'listed', shop: 'Walmart', url: 'https://www.walmart.com/ip/834007014' },
  { id: 'filament', group: 'Body', name: 'Filament', why: 'Internal carrier, back cover and stand.', price: 15, basis: 'estimate' },
  { id: 'paint', group: 'Body', name: 'Silver and satin black spray paint', why: 'Metallic silver for the frame, black for the faceplate.', price: 14, basis: 'estimate' },
  { id: 'hardware', group: 'Body', name: 'Machine screws, nuts, USB cables, speaker lead', why: 'Two USB cables, one short lead with a JST plug.', price: 18, basis: 'estimate' },
  { id: 'hat', group: 'Optional', name: 'Raspberry Pi AI HAT+ 2 (Hailo-10H)', why: 'Can run speech recognition on the Pi. HAL does not need it: everything here works without one.', price: 200, basis: 'listed', shop: 'Raspberry Pi', url: 'https://www.raspberrypi.com/products/ai-hat-plus-2/', optional: true },
];

export const mini: Part[] = [
  { id: 'board', group: 'Electronics', name: 'Waveshare ESP32-S3-Touch-AMOLED-1.75', why: 'Round screen, two microphones, audio codec and Wi-Fi on one board. $29.99 to $39.99 by version.', price: 39.99, basis: 'listed', shop: 'Waveshare', url: 'https://www.waveshare.com/product/esp32-related/displays/amoled.htm' },
  { id: 'speaker', group: 'Electronics', name: 'Boxed 8 Ω 3 W speaker, 28 × 31 × 16 mm', why: 'With side tabs. Plugs into the speaker header on the board.', price: 5, basis: 'estimate' },
  { id: 'camera', group: 'Electronics', name: 'Seeed XIAO ESP32S3 Sense', why: 'HAL’s sight. Leave it out and HAL still talks, but does not know who you are.', price: 18.9, basis: 'listed', shop: 'Seeed', url: 'https://www.seeedstudio.com/XIAO-ESP32S3-Sense-p-5639.html' },
  { id: 'power', group: 'Electronics', name: 'USB supply and two USB-C cables', why: 'One cable for the display, one for the camera. Slim plugs fit best.', price: 18, basis: 'estimate' },
  { id: 'dome', group: 'Case', name: '2 in clear dome with flange', why: '50 mm hemisphere on a 56 × 1.5 mm flange.', price: 5, basis: 'estimate' },
  { id: 'filament', group: 'Case', name: 'Filament: silver, black, a little white', why: 'About 320 g if every part were solid.', price: 8, basis: 'estimate' },
  { id: 'hardware', group: 'Case', name: 'Screws and heat-set inserts', why: 'M2, M2.5 and M3. Full list below.', price: 8, basis: 'estimate' },
  { id: 'label', group: 'Case', name: 'Clear laser labels, 4 × 3.33 in', why: 'One label makes seven nameplates.', price: 6, basis: 'estimate' },
  { id: 'host', group: 'Optional', name: 'A small always-on computer for the brain', why: 'Only if you do not already have a machine that runs Docker.', price: 150, basis: 'estimate', optional: true },
];

export const total = (parts: Part[]): number => parts.filter((p) => !p.optional).reduce((sum, p) => sum + p.price, 0);
