// PNG uses the reflected IEEE CRC-32 polynomial.
const table = new Int32Array(256);
for (let index = 0; index < table.length; index++) {
  let value = index;
  for (let bit = 0; bit < 8; bit++) {
    value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
  }
  table[index] = value;
}

exports.buf = function buf(bytes) {
  let checksum = -1;
  for (const byte of bytes) {
    checksum = (checksum >>> 8) ^ table[(checksum ^ byte) & 0xff];
  }
  return ~checksum;
};
