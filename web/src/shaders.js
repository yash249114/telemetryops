const NOISE = `
float h31(vec3 p){p=fract(p*vec3(.1031,.1030,.0973));p+=dot(p,p.yxz+33.33);return fract((p.x+p.y)*p.z);}
vec3 h33(vec3 p){p=fract(p*vec3(.1031,.1030,.0973));p+=dot(p,p.yxz+33.33);return fract((p.xxy+p.yxx)*p.zyx);}
float noise(vec3 p){
  vec3 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
  return mix(mix(mix(h31(i),h31(i+vec3(1,0,0)),f.x),mix(h31(i+vec3(0,1,0)),h31(i+vec3(1,1,0)),f.x),f.y),
             mix(mix(h31(i+vec3(0,0,1)),h31(i+vec3(1,0,1)),f.x),mix(h31(i+vec3(0,1,1)),h31(i+vec3(1,1,1)),f.x),f.y),f.z);
}
float fbm(vec3 p){float a=.5,s=0.;for(int i=0;i<4;i++){s+=a*noise(p);p=p*2.03+7.1;a*=.5;}return s;}
vec3 starLayer(vec3 d,float s,float cut,float size){
  vec3 q=d*s,c=floor(q),h=h33(c);
  if(h.x<cut)return vec3(0);
  vec3 sp=normalize(c+.3+.4*h33(c+9.7));
  float r=length(d-sp)*s;
  float tw=.75+.25*sin(uTime*(1.+3.*h.y)+h.z*40.);
  float b=exp(-r*r/(size*size))*tw*(.35+h.y*h.y*1.6);
  return b*mix(vec3(1.,.72,.5),vec3(.72,.84,1.),h.z);
}
vec3 sky(vec3 d){
  vec3 c=starLayer(d,38.,.86,.075)*1.5+starLayer(d,80.,.8,.11)*.7+starLayer(d,150.,.8,.17)*.35;
  float band=exp(-pow(dot(d,normalize(vec3(.35,.86,-.3)))*2.6,2.));
  float n=fbm(d*3.2+3.);
  c+=band*(vec3(.055,.075,.11)*n+vec3(.10,.045,.022)*pow(n,3.)*2.4);
  return c;
}`;

const HEAD = `#version 300 es
precision highp float;
uniform vec2 uRes;uniform float uTime,uAlpha;uniform vec2 uMouse;
out vec4 frag;`;

export const QUAD_VS = `#version 300 es
void main(){vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2);gl_Position=vec4(p*2.-1.,0,1);}`;

// Null geodesics around a Schwarzschild black hole (rs = 1) with a thin, Doppler-beamed disc.
export const HOLE_FS = `${HEAD}
uniform float uDive;uniform vec2 uOff;
${NOISE}
float streaks(vec3 p,float r,float t){
  float w=2.6*pow(r,-1.5);
  float a=atan(p.z,p.x),T=14.,s=0.;
  for(int k=0;k<2;k++){
    float ph=fract(t/T+float(k)*.5),b=a+w*(ph-.5)*T;
    s+=(1.-abs(ph*2.-1.))*fbm(vec3(cos(b)*1.7,sin(b)*1.7,r*3.4)+float(k)*19.);
  }
  return s;
}
vec4 disc(vec3 p,vec3 v){
  float r=length(p.xz);
  if(r<2.3||r>10.)return vec4(0);
  float edge=smoothstep(2.35,3.1,r)*smoothstep(10.,4.6,r);
  float n=streaks(p,r,uTime);
  float dens=edge*smoothstep(.24,.72,n);
  vec3 orbit=normalize(vec3(-p.z,0,p.x))*sqrt(.5/(r-1.));
  float g=sqrt(1.-1./r)/(1.+dot(orbit,normalize(v)));
  float temp=pow(3./r,.9)*g;
  vec3 c=mix(vec3(.75,.10,.02),vec3(1.,.42,.13),smoothstep(.25,.75,temp));
  c=mix(c,vec3(1.,.86,.70),smoothstep(.7,1.25,temp));
  c=mix(c,vec3(.80,.90,1.),smoothstep(1.2,1.9,temp));
  return vec4(c*pow(g,3.2)*(.35+2.6*n*n)*pow(3./r,1.2)*2.6,clamp(dens*1.15,0.,1.));
}
void main(){
  vec2 uv=(gl_FragCoord.xy-.5*uRes)/min(uRes.y,uRes.x*1.25);
  float e=uDive*uDive*(3.-2.*uDive);
  uv-=uOff*(1.-e);
  float D=mix(17.,2.1,pow(e,.8)),el=mix(.135,.55,e)+uMouse.y*.05,az=uTime*.012+uMouse.x*.12+e*1.1;
  vec3 ro=D*vec3(cos(el)*sin(az),sin(el),cos(el)*cos(az));
  vec3 f=-normalize(ro),r=normalize(cross(f,vec3(sin(-.24),cos(-.24),0))),u=cross(r,f);
  vec3 v=normalize(f*mix(1.55,.9,e)+uv.x*r+uv.y*u),p=ro;
  float b=dot(p,v),q=b*b-dot(p,p)+144.;
  vec3 col=vec3(0);float tr=1.,haze=0.;bool cap=false;
  if(q>0.){
    p+=v*max(0.,-b-sqrt(q));
    vec3 hh=cross(p,v);float h2=dot(hh,hh);
    for(int i=0;i<110;i++){
      float R=length(p);
      if(R<1.02){cap=true;break;}
      if(R>12.2&&dot(p,v)>0.)break;
      float dt=.095*R*mix(1.,.55,smoothstep(3.,1.2,R));
      vec3 o=p;
      v+=-1.5*h2*p/(R*R*R*R*R)*dt;
      p+=v*dt;
      haze+=tr*exp(-abs(p.y)*3.2)*smoothstep(2.,3.4,R)*dt/(R*R*R);
      if(o.y*p.y<0.){
        vec4 d=disc(mix(o,p,o.y/(o.y-p.y)),v);
        col+=tr*d.rgb*d.a;tr*=1.-d.a*.92;
        if(tr<.02)break;
      }
    }
  }
  if(!cap&&tr>.02)col+=tr*sky(normalize(v));
  col+=haze*vec3(1.,.42,.16)*.55;
  col=1.-exp(-col*1.25);
  frag=vec4(pow(col,vec3(.9))*uAlpha,1);
}`;

export const SKY_FS = `${HEAD}
uniform float uYaw;
${NOISE}
void main(){
  vec2 uv=(gl_FragCoord.xy-.5*uRes)/uRes.y;
  float a=uTime*.006+uYaw+uMouse.x*.05;
  vec3 d=normalize(vec3(uv.x,uv.y+uMouse.y*.03,1.4));
  d.xz=mat2(cos(a),-sin(a),sin(a),cos(a))*d.xz;
  frag=vec4(sky(d)*.8*uAlpha,1);
}`;

export const PLANET_FS = `${HEAD}
uniform float uRise;
${NOISE}
void main(){
  vec2 uv=(gl_FragCoord.xy-.5*uRes)/uRes.y;
  float asp=uRes.x/uRes.y,R=max(1.9,asp*1.15);
  vec2 c=vec2(0.,-R-.16+uMouse.y*.01);
  float d=length(uv-c)-R;
  vec2 sdir=normalize(vec2(min(.34,asp*.22)+uMouse.x*.01,R));
  vec2 sun=c+sdir*(R+mix(-.10,.035,uRise));
  float ds=length(uv-sun),near=exp(-ds*ds*3.),wide=exp(-ds*1.5);
  vec3 col=vec3(0);
  float lift=smoothstep(0.,.75,uRise);
  if(d>0.){
    vec3 rd=normalize(vec3(uv,1.4));
    col+=sky(rd)*(1.-.8*wide*lift);
    col+=vec3(.16,.36,.78)*exp(-d*22.)*(.10+1.25*wide*lift);
    col+=vec3(1.,.44,.16)*exp(-d*46.)*near*1.5*lift;
    col+=vec3(1.,.90,.78)*(smoothstep(.030,.022,ds)*3.+.0065/(ds*ds+.004))*lift;
    col+=vec3(1.,.55,.26)*exp(-abs(uv.y-sun.y)*90.)*exp(-abs(uv.x-sun.x)*2.4)*.5*lift;
  }else{
    vec2 q=(uv-c)/R;float z=sqrt(max(0.,1.-dot(q,q)));
    float a=uTime*.008;
    vec3 n=vec3(q.x*cos(a)-z*sin(a),q.y,q.x*sin(a)+z*cos(a));
    float land=smoothstep(.47,.56,fbm(n*5.+2.));
    float town=smoothstep(.46,.72,fbm(n*22.+11.));
    float grid=pow(noise(n*230.),5.)*2.6+pow(noise(n*110.),4.);
    float cloud=smoothstep(.45,.8,fbm(n*vec3(7.,15.,7.)+uTime*.006));
    col+=vec3(.008,.014,.026)+vec3(.012,.018,.026)*land+vec3(.02,.028,.04)*cloud;
    col+=vec3(1.,.56,.24)*land*town*grid*(1.-cloud*.8)*1.5;
    col+=vec3(.16,.38,.85)*exp(d*26.)*(.07+1.1*wide*lift);
    col+=vec3(1.,.50,.22)*exp(d*60.)*near*1.4*lift;
    col+=vec3(.9,.5,.28)*cloud*near*exp(d*9.)*.5*lift;
  }
  col=1.-exp(-col*1.25);
  frag=vec4(col*uAlpha,1);
}`;

export const DUST_VS = `#version 300 es
precision highp float;
layout(location=0)in vec3 a0;layout(location=1)in vec3 a1;layout(location=2)in vec3 a2;
layout(location=3)in vec3 a3;layout(location=4)in vec3 a4;layout(location=5)in vec4 aSeed;
uniform vec2 uRes,uShift,uMouse;uniform float uTime,uForm,uSpin,uTilt,uZoom,uPulse,uPx;
out vec4 vC;
void main(){
  vec3 P[5]=vec3[5](a0,a1,a2,a3,a4);
  float f=clamp(uForm,0.,4.);int i=int(min(floor(f),3.));
  float m=smoothstep(aSeed.x*.45,aSeed.x*.45+.55,f-float(i));
  vec3 p=mix(P[i],P[i+1],m);
  float mid=m*(1.-m)*4.;
  p+=mid*(aSeed.yzw-.5)*1.6;
  p+=.035*sin(uTime*(.4+aSeed.y)+aSeed.zwx*40.);
  float core=length(p);
  float wave=exp(-pow(core-uPulse*7.,2.)*2.5)*exp(-uPulse*1.8)*step(.001,uPulse);
  p+=normalize(p+1e-4)*wave*.7;
  float a=uSpin;p.xz=mat2(cos(a),-sin(a),sin(a),cos(a))*p.xz;
  float t=uTilt+uMouse.y*.06;p.yz=mat2(cos(t),-sin(t),sin(t),cos(t))*p.yz;
  float z=uZoom-p.z;
  vec2 q=p.xy*1.7/max(z,.1);
  q.x*=uRes.y/uRes.x;
  gl_Position=vec4(q+uShift,0,z<.4?-2.:1.);
  float big=step(.985,aSeed.w);
  gl_PointSize=min(uPx*(1.5+aSeed.y*1.5+big*4.+wave*4.)*8./max(z,.4),44.*uPx);
  float heat=max(smoothstep(1.35,.15,core),max(wave,step(.95,aSeed.z)*.8));
  vec3 c=mix(vec3(.58,.70,.86),vec3(1.,.50,.22),heat);
  vC=vec4(c,(.20+.42*aSeed.y+big*.25+wave)*smoothstep(.4,3.,z)*(1.-.35*mid));
}`;

export const DUST_FS = `#version 300 es
precision highp float;in vec4 vC;uniform float uAlpha;out vec4 frag;
void main(){float r=length(gl_PointCoord-.5)*2.;frag=vec4(vC.rgb*vC.a*uAlpha*exp(-r*r*3.5)*step(r,1.),1);}`;
