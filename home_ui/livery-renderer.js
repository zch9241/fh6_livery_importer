// The preview owns its WebGL context. All draw inputs come from the local read-only service.
window.LiveryRenderer = (() => {
  "use strict";

  function decode(buffer) {
    const length = new DataView(buffer).getUint32(0, true);
    const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)));
    if (header.version !== 1) throw new Error("预览数据版本已更改。请刷新页面。");
    function bytes([start, size]) { return new Uint8Array(buffer, 4 + length + start, size); }
    return {...header, bytes};
  }

  function program(gl, vertex, fragment) {
    const result = gl.createProgram();
    for (const [type, text] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, "#version 300 es\nprecision highp float;\n" + text);
      gl.compileShader(shader);
      gl.attachShader(result, shader);
      gl.deleteShader(shader);
    }
    gl.linkProgram(result);
    if (!gl.getProgramParameter(result, gl.LINK_STATUS)) {
      const log = gl.getAttachedShaders(result).map(s => gl.getShaderInfoLog(s)).join("\n");
      throw new Error("无法编译 3D 着色器。请检查显卡驱动。\n" + log + gl.getProgramInfoLog(result));
    }
    gl.useProgram(result);
    const uniforms = {};
    for (let i = 0; i < gl.getProgramParameter(result, gl.ACTIVE_UNIFORMS); ++i) {
      const {name} = gl.getActiveUniform(result, i);
      uniforms[name] = gl.getUniformLocation(result, name);
    }
    return {result, ...uniforms};
  }

  function texture(gl, unit, size, pixels, single = false) {
    const tex = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, single ? gl.NEAREST : gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, single ? gl.NEAREST : gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, single ? gl.R8 : gl.RGBA8, ...size, 0,
      single ? gl.RED : gl.RGBA, gl.UNSIGNED_BYTE, pixels);
    return tex;
  }

  function upload(gl, packet, geometry, sizes) {
    const buffers = [];
    for (const [target, range] of [[gl.ARRAY_BUFFER, geometry.vertices], [gl.ELEMENT_ARRAY_BUFFER, geometry.indices]]) {
      const buffer = gl.createBuffer();
      buffers.push(buffer);
      gl.bindBuffer(target, buffer);
      gl.bufferData(target, packet.bytes(range), gl.STATIC_DRAW);
    }
    const stride = sizes.reduce((sum, size) => sum + 4 * size, 0);
    let offset = 0;
    sizes.forEach((size, index) => {
      gl.enableVertexAttribArray(index);
      gl.vertexAttribPointer(index, size, gl.FLOAT, false, stride, offset);
      offset += 4 * size;
    });
    return buffers;
  }

  const vinylVertex = `
    layout(location=0) in vec3 point;
    uniform vec3 rowX, rowY;
    uniform vec2 extent;
    out vec2 atlas, decalUV;
    out float opacity;
    void main(){
      vec3 p = vec3(point.xy, 1.);
      atlas = vec2(.5) + vec2(dot(p,rowX), -dot(p,rowY))/extent;
      gl_Position = vec4(2.*atlas-1.,0.,1.);
      opacity = point.z;
      decalUV = .5 + vec2(point.x,-point.y)/216.;
    }`;

  const vinylFragment = `
    in vec2 atlas, decalUV;
    in float opacity;
    uniform vec4 color;
    uniform int face;
    uniform bool raster;
    uniform sampler2D ownership, logo;
    out vec4 frag;
    void main(){
      int owner = int(texture(ownership,atlas).r*255.+.5) & 15;
      if(owner != 0 && owner != face) discard;
      vec4 source = raster ? texture(logo,decalUV) : color;
      float a = source.a * opacity;
      frag = vec4(source.rgb*a, a);
    }`;

  // Resolve in tiles. Even the 8192-wide atlas uses at most one 2048² MSAA surface.
  async function compose(gl, packet, scale, signal, onlyFace = 0) {
    const {art, bytes} = packet;
    const [width, height] = art.size.map(n => n * scale);
    if (Math.max(width, height) > Math.min(gl.getParameter(gl.MAX_TEXTURE_SIZE), ...gl.getParameter(gl.MAX_VIEWPORT_DIMS))) {
      throw new Error("纹理尺寸超出显卡限制。请降低纹理精度。");
    }
    const u = program(gl, vinylVertex, vinylFragment);
    const buffers = upload(gl, packet, art, [3]);
    const decals = new Map();
    const atlas = texture(gl, 0, [width, height], null);
    texture(gl, 1, art.size, bytes(art.ownership), true);
    gl.uniform1i(u.ownership, 1);
    gl.uniform1i(u.logo, 2);
    gl.uniform2f(u.extent, ...art.size);
    // A complete sampler is required even when the raster branch isn't taken.
    const blank = texture(gl, 2, [1,1], new Uint8Array(4));
    const output = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, output);
    const tw = Math.min(width, 2048), th = Math.min(height, 2048);
    const resolved = texture(gl, 3, [tw, th], null);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, resolved, 0);
    gl.activeTexture(gl.TEXTURE2);
    const tile = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, tile);
    const target = gl.createRenderbuffer();
    gl.bindRenderbuffer(gl.RENDERBUFFER, target);
    const samples = Math.min(gl.getParameter(gl.MAX_SAMPLES), 4);
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.RGBA8, tw, th);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, target);
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
      throw new Error("纹饰缓冲区分配失败。请降低纹理精度。");
    }
    gl.enable(gl.BLEND);
    gl.clearColor(0,0,0,0);
    const data = bytes(art.layers);
    const f = new Float32Array(data.buffer, data.byteOffset, data.length / 4);
    const h = new Uint16Array(data.buffer, data.byteOffset, data.length / 2);
    let lastYield = performance.now();
    for (let y = 0; y < height; y += th) for (let x = 0; x < width; x += tw) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, tile);
      gl.viewport(-x, -y, width, height);
      gl.clear(gl.COLOR_BUFFER_BIT);
      let previous = -1, lastLogo = null;
      for (let i = 0; i < f.length; i += 8) {
        if (i % 4096 === 0 && performance.now() - lastYield > 15) {
          await new Promise(resolve => setTimeout(resolve, 0));
          signal.throwIfAborted();
          lastYield = performance.now();
        }
        const id = h[2*i], flags = h[2*i+1];
        if (onlyFace && (flags & 15) !== onlyFace) continue;
        const shape = art.shapes[id];
        if (flags !== previous) {
          gl.uniform1i(u.face, flags & 15);
          gl.blendFunc(flags & 16 ? gl.ZERO : gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
          previous = flags;
        }
        if (shape.image && !decals.has(id)) decals.set(id, texture(gl, 2, shape.size, bytes(shape.image)));
        const logo = decals.get(id);
        if (lastLogo !== logo) {
          gl.bindTexture(gl.TEXTURE_2D, logo || blank);
          gl.uniform1i(u.raster, Boolean(logo));
          lastLogo = logo;
        }
        gl.uniform3f(u.rowX, f[i+3], f[i+4], f[i+1]);
        gl.uniform3f(u.rowY, f[i+5], f[i+6], f[i+2]);
        const j = 4*i + 28;
        gl.uniform4f(u.color, data[j]/255, data[j+1]/255, data[j+2]/255, data[j+3]/255);
        gl.drawElements(gl.TRIANGLES, shape.count, gl.UNSIGNED_INT, 4 * shape.start);
      }
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, output);
      const w = Math.min(tw, width - x), ht = Math.min(th, height - y);
      // WebGL requires identical source and destination bounds for MSAA resolves.
      gl.blitFramebuffer(0, 0, w, ht, 0, 0, w, ht, gl.COLOR_BUFFER_BIT, gl.NEAREST);
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, output);
      gl.activeTexture(gl.TEXTURE0);
      gl.copyTexSubImage2D(gl.TEXTURE_2D, 0, x, y, 0, 0, w, ht);
      gl.activeTexture(gl.TEXTURE2);
    }
    gl.disable(gl.BLEND);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.deleteFramebuffer(output);
    gl.deleteTexture(resolved);
    gl.deleteFramebuffer(tile);
    gl.deleteRenderbuffer(target);
    gl.deleteProgram(u.result);
    for (const tex of [blank, ...decals.values()]) gl.deleteTexture(tex);
    buffers.forEach(buffer => gl.deleteBuffer(buffer));
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, atlas);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    const ext = gl.getExtension("EXT_texture_filter_anisotropic");
    if (ext) gl.texParameterf(gl.TEXTURE_2D, ext.TEXTURE_MAX_ANISOTROPY_EXT,
      Math.min(gl.getParameter(ext.MAX_TEXTURE_MAX_ANISOTROPY_EXT), 8));
    if (gl.getError() !== gl.NO_ERROR) throw new Error("纹饰合成失败。请降低纹理精度后重试。");
    return {atlas, samples};
  }


  const carVertex = `
    layout(location=0) in vec3 position;
    layout(location=1) in vec3 normal;
    layout(location=2) in vec2 uv;
    uniform mat4 model;
    uniform mat3 camera;
    uniform vec3 eye;
    uniform vec2 focal, pan, uvScale;
    out vec3 world, n;
    out vec2 atlas;
    void main(){
      world = (model * vec4(position,1.)).xyz;
      n = normalize(transpose(inverse(mat3(model))) * normal);
      world.x = -world.x;
      n.x = -n.x;
      vec3 p = (world-eye) * camera;
      float depth = -p.z;
      gl_Position = vec4(p.xy*focal + pan*depth, depth*1.002-.10, depth);
      atlas = uv * uvScale;
    }`;

  const surfaceFragment = `
    in vec3 world, n;
    in vec2 atlas;
    uniform vec3 eye, paint, tint;
    uniform vec4 response;
    uniform int kind, finish;
    uniform sampler2D decals, ownership;
    out vec4 frag;

    vec3 linear(vec3 c){
      return mix(c/12.92, pow((c+.055)/1.055, vec3(2.4)), step(.04045,c));
    }
    vec3 srgb(vec3 c){
      c=max(c,vec3(0.));
      return mix(12.92*c,1.055*pow(c,vec3(1./2.4))-.055,step(.0031308,c));
    }
    float fresnel(float x){return pow(clamp(1.-x,0.,1.),5.);}
    float band(float x,float w,float blur){
      return 1.-smoothstep(w,w+blur,abs(x));
    }
    // Analytic studio environment in linear light. Soften each area light by roughness.
    vec3 studio(vec3 r,float rough){
      float b=.014+rough*rough*.88;
      vec3 e=mix(vec3(.065,.072,.091),vec3(.43,.48,.56),smoothstep(-.24,.52,r.y));
      e+=vec3(1.5,1.52,1.6)*band(r.y-.09,.025,b)*.45;
      e+=vec3(2.15,2.25,2.4)*band(r.y-.56+.16*r.x,.065,b)*smoothstep(-.5,.2,r.z);
      e+=vec3(3.,2.85,2.7)*band(r.x+.42,.12,b)*smoothstep(.18,.58,r.y);
      e+=vec3(2.6,2.65,2.8)*band(r.z+.62,.065,b)*smoothstep(.16,.48,r.y);
      return mix(e,vec3(.36,.39,.45),rough*.88);
    }
    vec3 specular(vec3 N,vec3 V,vec3 L,vec3 f0,float rough){
      vec3 H=normalize(V+L);
      float nv=max(.001,dot(N,V)), nl=max(0.,dot(N,L)), nh=max(0.,dot(N,H));
      float a=pow(max(.13,rough),4.);
      float d=nh*nh*(a-1.)+1.;
      float k=(rough+1.)*(rough+1.)*.125;
      vec3 f=mix(f0,vec3(1.),fresnel(dot(V,H)));
      return f*(a/(3.141593*d*d))*nl/(4.*mix(nv,1.,k)*mix(nl,1.,k));
    }
    void main(){
      vec3 N=normalize(n), V=normalize(eye-world);
      if(kind==2 && dot(N,V)<0.) discard;
      if(dot(N,V)<0.) N=-N;
      float nv=clamp(dot(N,V),.001,1.);
      float rough=response.x, metal=response.y, coat=response.z, opacity=response.w;
      vec3 base=mix(linear(paint),linear(tint),pow(1.-nv,1.6));
      if(finish>=6 && finish<=9){
        vec2 cell=vec2(world.x+world.y,world.z-world.y)*310.;
        float weave=mod(floor(cell.x)+floor(cell.y),2.);
        base=mix(base,vec3(.017,.021,.026),.82)*(.64+.7*weave);
      }
      if(kind==6){
        float groove=abs(fract(atlas.x*6.)-.5);
        base*=mix(.48,1.,smoothstep(.025,.055,groove));
      }
      float coverage=0.;
      if(kind==1 || kind==2){
        int bits=int(texture(ownership,atlas).r*255.+.5);
        vec4 layer=texture(decals,atlas);
        if((bits & (kind==1?16:32)) != 0 && layer.a>.002 &&
            all(greaterThanEqual(atlas,vec2(0.))) && all(lessThanEqual(atlas,vec2(1.)))){
          coverage=layer.a;
          base=mix(base,linear(clamp(layer.rgb/coverage,0.,1.)),coverage);
          metal=mix(metal,.025,coverage);
          rough=mix(rough,.48,coverage);
          coat=mix(coat,.30,coverage);
          opacity=mix(opacity,1.,coverage);
        }
      }
      vec3 L=normalize(vec3(-.56,.82,.42));
      vec3 B=normalize(vec3(.65,.6,-.55));
      vec3 R=reflect(-V,N);
      float bounce=smoothstep(-.12,.38,world.y);
      float diffuse=.44+.24*N.y+.34*max(0.,dot(N,L))+.22*max(0.,dot(N,B));
      vec3 color=base*diffuse*(1.-metal*.84)*mix(.6,1.,bounce);
      vec3 f0=mix(vec3(.038),base,metal);
      vec3 f=mix(f0,vec3(1.),fresnel(nv));
      color+=studio(R,rough)*f*(1.-rough*.58);
      color+=.35*specular(N,V,L,f0,rough)+.18*specular(N,V,B,f0,rough);
      color+=coat*studio(R,.13)*(.037+.52*fresnel(nv));
      if(kind==2 || kind==3){
        float glass=1.-coverage;
        color=mix(color,linear(paint)*.20+vec3(.009,.012,.017)+studio(R,.26)*(.056+.31*fresnel(nv)),glass);
        opacity=mix(opacity,1.,fresnel(nv));
      }
      if(kind==4) color+=base*.23;
      // Compress highlights without changing the dark tones.
      color=min(color,vec3(.60))+vec3(.40)*(1.-exp(-max(color-.60,vec3(0.))/.40));
      frag=vec4(srgb(color),opacity);
    }`;

  const backgroundVertex = `
    out vec2 screen;
    void main(){
      screen=vec2((gl_VertexID==1)?3.:-1., (gl_VertexID==2)?3.:-1.);
      gl_Position=vec4(screen,0.,1.);
    }`;
  const backgroundFragment = `
    in vec2 screen;
    uniform mat3 camera;
    uniform vec2 focal, pan;
    uniform vec3 eye, center, extent;
    uniform vec3 backdrop;
    out vec4 frag;
    void main(){
      vec3 dir=camera*vec3((screen-pan)/focal,-1.);
      float height=eye.y-center.y+extent.y;
      float s=0.;
      if(dir.y<-.001 && height>0.){
        vec2 pos=(eye.xz-center.xz-dir.xz*height/dir.y)/extent.xz;
        vec2 p=pow(abs(pos),vec2(3.6));
        s=.6*exp(-1.32*(p.x+p.y))+.22*exp(-.64*dot(pos,pos));
        vec2 tires=(abs(pos)-vec2(.77,.605))*vec2(6.,10.);
        s+=.38*exp(-dot(tires,tires));
      }
      vec3 bg=backdrop*(1.+.09*screen.y-.05*dot(screen,screen));
      frag=vec4(bg*(1.-min(.93,s)),1.);
    }`;

  // kind, fallback sRGB, roughness, metalness, clear coat, opacity
  const surfaces = {
    paint: [1,[190,195,202],.34,.12,.78,1], glass: [2,[22,31,43],.12,0,1,.82],
    lens: [3,[34,40,46],.12,0,1,.24], lensRed: [3,[160,6,10],.14,0,1,.64],
    lamp: [4,[179,188,194],.24,.8,.4,1], red: [4,[166,11,19],.24,.35,.6,1],
    chrome: [0,[209,213,219],.16,.98,.4,1], trim: [0,[42,44,49],.52,.06,.16,1],
    rim: [0,[156,160,165],.29,.75,.5,1], metal: [0,[101,104,108],.46,.68,.14,1],
    rubber: [0,[22,23,25],.87,0,0,1], tire: [6,[30,31,33],.88,0,0,1],
  };

  function properties([name, main, tint, finish]) {
    let [kind, color, rough, metal, coat, opacity] = surfaces[name];
    if (main) color = main;
    if (finish === 2) { rough = .43; coat = .42; }
    if ([3,6,8,50].includes(finish)) { rough = .78; coat = .035; metal = .04; }
    if ([4,70,71,72].includes(finish)) { rough = .31; metal = .54; coat = .92; }
    if ([12,13,14,16,17].includes(finish)) {
      rough = [14,17].includes(finish) ? .47 : .19;
      metal = .92;
      if (!main) color = finish === 13 ? [222,177,85] : [210,212,215];
    }
    return {kind, color: color.map(x => x/255), tint: (tint || color).map(x => x/255),
      response: [rough,metal,coat,opacity], finish, transparent: opacity < 1};
  }

  function bounds(packet) {
    const b = packet.bytes(packet.model.vertices);
    const data = new Float32Array(b.buffer,b.byteOffset,b.length/4);
    const low = [Infinity,Infinity,Infinity], high = [-Infinity,-Infinity,-Infinity];
    const ib = packet.bytes(packet.model.indices);
    const indices = new Uint32Array(ib.buffer,ib.byteOffset,ib.length/4);
    for (const {model:m,first,count} of packet.model.draws) {
      for (let j = first; j < first + count; ++j) {
        const k = indices[j]*8;
        for (let a = 0; a < 3; ++a) {
          const v = m[a]*data[k]+m[4+a]*data[k+1]+m[8+a]*data[k+2]+m[12+a];
          low[a] = Math.min(low[a],v);
          high[a] = Math.max(high[a],v);
        }
      }
    }
    const center = low.map((v,i) => (v+high[i])/2);
    const extent = high.map((v,i) => v-center[i]);
    center[0] *= -1; // Same handedness as the vertex shader.
    if (!extent.every(e => e > 0 && e < 40)) throw new Error("车辆模型尺寸无效。");
    return {center, extent};
  }

  function create(canvas) {
    const gl = canvas.getContext("webgl2", {alpha:false, antialias:true, powerPreference:"high-performance"});
    if (!gl) throw new Error("浏览器无法使用 WebGL 2。请启用硬件加速后重试。");
    const loss = gl.getExtension("WEBGL_lose_context");
    async function load(packet, scale, signal) {
      signal.throwIfAborted();
      const {samples} = await compose(gl,packet,scale,signal);
      signal.throwIfAborted();
      const {model, art} = packet;
      const {center,extent} = bounds(packet);
      const background = program(gl,backgroundVertex,backgroundFragment);
      const u = program(gl,carVertex,surfaceFragment);
      upload(gl,packet,model,[3,3,2]);
      gl.uniform2f(u.uvScale, ...art.size.map(v => 1024/v));
      gl.uniform1i(u.decals, 0);
      gl.uniform1i(u.ownership, 1);
      const draws = model.draws.map(draw => ({...draw,...properties(draw.material)}))
        .sort((a,b) => a.transparent - b.transparent || b.kind - a.kind);
      function draw({yaw,pitch,zoom,pan,backdrop}) {
        const aspect = gl.drawingBufferWidth/gl.drawingBufferHeight;
        const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
        const basis = [cy,0,-sy, -sy*sp,cp,-cy*sp, sy*cp,sp,cy*cp];
        const distance = 3.65 * Math.max(extent[0],extent[2]);
        const focal = Math.min(6.15,3.07*aspect) * zoom;
        const eye = center.map((v,i) => v + basis[6+i]*distance);
        function view(p) {
          gl.useProgram(p.result);
          gl.uniformMatrix3fv(p.camera,false,basis);
          gl.uniform3fv(p.eye,eye);
          gl.uniform2f(p.focal,focal/aspect,focal);
          gl.uniform2fv(p.pan,pan);
        }
        gl.viewport(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight);
        gl.disable(gl.DEPTH_TEST);
        gl.clear(gl.DEPTH_BUFFER_BIT);
        view(background);
        gl.uniform3fv(background.center,center);
        gl.uniform3fv(background.extent,extent);
        gl.uniform3fv(background.backdrop,backdrop);
        gl.drawArrays(gl.TRIANGLES,0,3);
        gl.enable(gl.DEPTH_TEST);
        view(u);
        let blending = false;
        for (const d of draws) {
          if (d.transparent && !blending) {
            gl.depthMask(false);
            gl.enable(gl.BLEND);
            gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
            blending = true;
          }
          gl.uniformMatrix4fv(u.model,false,d.model);
          gl.uniform3fv(u.paint,d.color);
          gl.uniform3fv(u.tint,d.tint);
          gl.uniform4fv(u.response,d.response);
          gl.uniform1i(u.kind,d.kind);
          gl.uniform1i(u.finish,d.finish);
          gl.drawElements(gl.TRIANGLES,d.count,gl.UNSIGNED_INT,d.first*4);
        }
        gl.depthMask(true);
        gl.disable(gl.BLEND);
      }
      if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("显卡资源不足。请降低模型或纹理精度。");
      return {draw, samples, center, extent};
    }
    return {load, dispose() { if (!gl.isContextLost()) loss?.loseContext(); }};
  }
  return {decode, compose, create};
})();
