import AppKit
let output = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
func draw(_ size: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext
    ctx.scaleBy(x: CGFloat(size) / 1024, y: CGFloat(size) / 1024)
    func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat) -> NSColor { NSColor(red:r,green:g,blue:b,alpha:1) }
    func rect(_ x: CGFloat,_ y: CGFloat,_ w: CGFloat,_ h: CGFloat,_ rad: CGFloat,_ fill: NSColor) {
        fill.setFill(); NSBezierPath(roundedRect: NSRect(x:x,y:y,width:w,height:h),xRadius:rad,yRadius:rad).fill()
    }
    func circle(_ x: CGFloat,_ y: CGFloat,_ d: CGFloat,_ fill: NSColor) {
        fill.setFill(); NSBezierPath(ovalIn:NSRect(x:x,y:y,width:d,height:d)).fill()
    }
    rect(44,44,936,936,215,color(0.08,0.15,0.19))
    rect(200,212,624,600,105,color(0.23,0.36,0.42))
    rect(226,238,572,548,84,color(0.12,0.22,0.27))
    circle(314,322,396,color(0.60,0.72,0.76))
    circle(338,346,348,color(0.22,0.36,0.41))
    circle(414,422,196,color(0.49,0.65,0.68))
    circle(475,483,74,color(0.88,0.94,0.94))
    rect(388,268,248,28,14,color(0.30,0.87,0.62))
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using:.png, properties:[:])!
}
for base in [16,32,128,256,512] {
    for scale in [1,2] {
        let name = "icon_\(base)x\(base)" + (scale == 2 ? "@2x" : "") + ".png"
        try draw(base * scale).write(to: output.appendingPathComponent(name))
    }
}

