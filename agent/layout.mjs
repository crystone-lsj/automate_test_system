import { deflateSync, crc32 } from 'node:zlib';

// Render only bounding boxes. Camera pixels, text, typed data and screen contents never enter the image.
export function layoutImage(nodes) {
  const width=192, height=256;
  const visible=nodes.filter(node=>[node.x,node.y,node.width,node.height].every(Number.isFinite) && node.width>0 && node.height>0);
  if (!visible.length) return;
  const sx=width/Math.max(...visible.map(n=>n.x+n.width),1);
  const sy=height/Math.max(...visible.map(n=>n.y+n.height),1);
  const bytes=Buffer.alloc((width+1)*height,255);
  for(let y=0;y<height;y++) bytes[y*(width+1)]=0;
  for(const n of visible) {
    const left=Math.max(0,Math.floor(n.x*sx)),top=Math.max(0,Math.floor(n.y*sy));
    const right=Math.min(width-1,Math.floor((n.x+n.width)*sx)),bottom=Math.min(height-1,Math.floor((n.y+n.height)*sy));
    for(let y=top;y<=bottom;y++) for(let x=left;x<=right;x++) {
      if(y===top||y===bottom||x===left||x===right) bytes[y*(width+1)+x+1]=n.dialog?0:n.clickable?90:185;
    }
  }
  const uint=value=>{const b=Buffer.alloc(4);b.writeUInt32BE(value);return b;};
  const chunk=(name,data)=>{
    const body=Buffer.concat([Buffer.from(name),data]);
    return Buffer.concat([uint(data.length),body,uint(crc32(body))]);
  };
  return Buffer.concat([Buffer.from('89504e470d0a1a0a','hex'),chunk('IHDR',Buffer.concat([uint(width),uint(height),Buffer.from([8,0,0,0,0])])),
    chunk('IDAT',deflateSync(bytes)),chunk('IEND',Buffer.alloc(0))]);
}
