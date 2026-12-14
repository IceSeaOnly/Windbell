// Build the raster sizes Chrome and macOS actually display from the shared brand artwork.
import AppKit
import Foundation
import ImageIO

let args = CommandLine.arguments
let master = URL(fileURLWithPath: args[1])
let art = URL(fileURLWithPath: args[2])
let iconset = URL(fileURLWithPath: args[3])
let source = CGImageSourceCreateWithURL(master as CFURL, nil)!
let chime = CGImageSourceCreateImageAtIndex(source, 0, nil)!
let space = CGColorSpace(name: CGColorSpace.sRGB)!

func color(_ red: CGFloat, _ green: CGFloat, _ blue: CGFloat) -> CGColor {
  CGColor(srgbRed: red / 255, green: green / 255, blue: blue / 255, alpha: 1)
}
func render(_ pixels: Int, tile: Bool, compact: Bool, to dest: URL) throws {
  // Supersample small assets so crisp edges survive at toolbar scale.
  let scale = CGFloat(pixels < 128 ? 4 : 1)
  let high = Int(CGFloat(pixels) * scale)
  let ctx = CGContext(
    data: nil, width: high, height: high, bitsPerComponent: 8, bytesPerRow: 0, space: space,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
  ctx.scaleBy(x: CGFloat(high) / 1024, y: CGFloat(high) / 1024)
  if tile {
    let frame = CGRect(x: 39, y: 41, width: 946, height: 946)
    let shape = CGPath(roundedRect: frame, cornerWidth: 205, cornerHeight: 205, transform: nil)
    ctx.saveGState()
    ctx.setShadow(
      offset: CGSize(width: 0, height: -7), blur: 15, color: CGColor(gray: 0, alpha: 0.20))
    ctx.addPath(shape)
    ctx.setFillColor(color(28, 42, 73))
    ctx.fillPath()
    ctx.restoreGState()
    ctx.saveGState()
    ctx.addPath(shape)
    ctx.clip()
    let gradient = CGGradient(
      colorsSpace: space,
      colors: [color(64, 83, 126), color(30, 45, 78), color(22, 31, 52)] as CFArray,
      locations: [0, 0.58, 1])!
    ctx.drawLinearGradient(
      gradient, start: CGPoint(x: 32, y: 1000), end: CGPoint(x: 950, y: 32),
      options: [.drawsAfterEndLocation, .drawsBeforeStartLocation])
    ctx.restoreGState()
  }
  let height: CGFloat = tile ? 856 : 1065
  let width = height * (compact ? 1.37 : 1.06)
  ctx.interpolationQuality = .high
  ctx.draw(
    chime, in: CGRect(x: 512 - width * 0.466, y: (1024 - height) / 2, width: width, height: height))
  let image = ctx.makeImage()!
  let final = CGContext(
    data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0, space: space,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
  final.interpolationQuality = .high
  final.draw(image, in: CGRect(x: 0, y: 0, width: pixels, height: pixels))
  let data = NSBitmapImageRep(cgImage: final.makeImage()!).representation(
    using: .png, properties: [:])!
  try data.write(to: dest, options: .atomic)
}
for size in [16, 19, 24, 32, 38, 48, 64, 128] {
  try render(
    size, tile: false, compact: size <= 48, to: art.appendingPathComponent("icon-\(size).png"))
}
try render(256, tile: false, compact: false, to: art.appendingPathComponent("chime.png"))
for size in [16, 32, 128, 256, 512] {
  for factor in [1, 2] {
    let suffix = factor == 1 ? "" : "@2x"
    try render(
      size * factor, tile: true, compact: size <= 32,
      to: iconset.appendingPathComponent("icon_\(size)x\(size)\(suffix).png"))
  }
}
