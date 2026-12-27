#version 330 core
in vec2 uv;
out vec4 color;
uniform vec4 tempo; // time, theme, world aspect, pulse
uniform vec4 camera; // composition center, yaw, head pitch, event age
float hash(vec2 p) {
    vec3 q=fract(p.xyx*vec3(.1031,.11369,.13787));
    q+=dot(q,q.yzx+19.19);
    return fract((q.x+q.y)*q.z);
}
float noise(vec2 p){
    vec2 i=floor(p),f=fract(p);
    f=f*f*(3.-2.*f);
    return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),
        mix(hash(i+vec2(0,1)),hash(i+1.),f.x),f.y);
}
float mist(vec2 p){
    return noise(p)*.575+noise(p*2.1)*.27+noise(p*4.46)*.113+noise(p*8.85)*.042;
}
float band(float d,float w){return 1.-smoothstep(0.,w,abs(d));}
float starfield(vec2 p, float t) {
    vec2 idx=floor(p);
    float h=hash(idx);
    vec2 f=fract(p)-.2-.6*vec2(fract(173.*h),fract(h*397.));
    float flicker=.6+.4*sin(t*2.+h*69.);
    return (band(length(f),.058)+band(length(f),.25)*.17)*flicker*step(.64,h);
}
mat2 turn(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}
vec3 palette(int i,int level){
    const vec3 top[10]=vec3[10](vec3(.015,.25,.26),vec3(.045,.034,.19),vec3(.14,.48,.86),vec3(.56,.20,.22),vec3(.14,.24,.34),vec3(.018,.48,.66),vec3(.023,.024,.15),vec3(.15,.34,.44),vec3(.075,.026,.22),vec3(.16,.19,.22));
    const vec3 glow[10]=vec3[10](vec3(.65,.989,.73),vec3(.59,.47,.97),vec3(1.,.86,.72),vec3(1.,.78,.375),vec3(1.,.805,.545),vec3(.04,.88,.86),vec3(.08,.43,.83),vec3(.80,.96,.898),vec3(.98,.19,.62),vec3(.91,.92,.90));
    const vec3 floorTint[10]=vec3[10](vec3(.008,.16,.153),vec3(.069,.05,.20),vec3(.055,.25,.51),vec3(.31,.069,.08),vec3(.265,.184,.16),vec3(.006,.033,.164),vec3(.034,.025,.125),vec3(.05,.218,.242),vec3(.028,.015,.138),vec3(.035,.044,.049));
    return level==0?top[i]:level==1?glow[i]:floorTint[i];
}
void main(){
    float t=tempo.x,ar=tempo.z,boost=tempo.w;
    int theme=int(tempo.y);
    vec2 p=vec2((uv.x-camera.x)*ar,uv.y);
    float shift=camera.y*.12+sin(t*.33)*.067;
    vec2 v=p+vec2(shift,.055*camera.z);
    float y=v.y;
    bool pixel=theme==8;
    if(pixel) v=floor(v*126.)/126.;
    vec3 high=palette(theme,0),mid=palette(theme,1),low=palette(theme,2);
    vec3 shine=mix(mid,vec3(1.),.71);
    vec3 col=mix(mid,high,smoothstep(.36,1.04,y));
    float f=mist(v*vec2(1.15,3.42)+vec2(t*.047,0.));
    col+=.13*(f-.44);
    vec2 star=v-vec2(-min(ar*.305,.72),.675+.028*sin(.63*t));
    float d=length(star);
    bool outer=theme==6||theme==1;
    if(theme==5){
        // Refracted shafts, layered caustics, bubbles and schooling fish.
        col=mix(low,high,y)+mid*max(0.,.28-length(star)*.28);
        float rays=mist(vec2(v.x*.93+y*.31+sin(y*4.+t)*.012,t*.053)*vec2(7.,1.));
        float a=sin(12.*v.x+sin(y*18.+t)+t);
        float b=sin(20.*y+sin(v.x*7.-t)+t*.83);
        col+=mid*(pow(rays,3.)*(.33+1.21*y)+band(a+b,.15)*.12*y*y);
        vec2 bubble=vec2(v.x*7.,v.y*5.-t*.35);
        float life=hash(floor(bubble));
        col+=band(length(fract(bubble)-.5)-.165*life,.024)*.43*shine*step(.78,life);
        for(int k=0;k<7;k++){
            float i=float(k);
            vec2 q=(v-vec2(mod(t*.18+i*.13,ar+2.)-ar*.67,.53+sin(i*31.+t*.9)*.096+i*.037))*vec2(19.,58.);
            float fish=min(length(q)-1.,max(abs(q.x+1.28)-.35,abs(q.y)-.91*abs(q.x+.8)));
            col=mix(col,low,.63*(1.-smoothstep(-.12,.12,fish)));
        }
    }else{
        col+=shine*(.13*exp(-d*3.7)+.22*exp(-d*9.));
        if(outer || pixel){
            col+=shine*starfield(v*vec2(11.)+vec2(.23*t,0.),t);
            col+=.18*mist(v*3.+t*.018)*vec3(.61,.37,1.);
        }
        if(theme==6){
            vec2 planet=turn(.34)*star;
            float r=.202;
            float orbit=length(planet*vec2(1.,4.6));
            float belts=band(orbit-.32,.042)*.58+band(orbit-.39,.004)+band(orbit-.264,.009);
            float height=sqrt(max(0.,r*r-d*d));
            float diffuse=max(0.,dot(vec3(star,height)/r,vec3(.67,.67,.31)));
            vec3 gas=mix(vec3(.25,.14,.52),vec3(1.,.74,.54),noise(vec2(planet.y*45.+sin(planet.x*21.+t)*.4,1.)));
            col=mix(col,gas*(.36+diffuse)+vec3(.3,.63,1.)*pow(1.-height/r,2.),1.-smoothstep(r-.003,r,d));
            if(planet.y<0. || d>r) col+=vec3(.64,.78,1.)*belts;
        }else if(theme==1 || pixel || theme==3 || theme==7 || theme==9){
            float ball=1.-smoothstep(.136,.141,d);
            if(pixel) ball*=step(.2,fract(star.y*37.));
            if(theme==1) ball*=smoothstep(.105,.11,length(star-vec2(.048,.03)));
            col=mix(col,pixel?mix(vec3(1.,.28,.36),vec3(1.,.94,.44),smoothstep(-.12,.12,star.y)):shine,ball);
        }
        // Aurora ribbons catch light in the upper air.
        if(theme==0 || outer || theme==8){
            float h=y-.61-.095*sin(v.x*2.8+t*.6)-.044*cos(v.x*4.71-t*.71);
            float beams=.35+.65*noise(vec2(v.x*32.+y*4.-t,t*.26));
            float silk=exp(-abs(h)*8.)*smoothstep(-.022,.09,h)*beams;
            col+=mix(mid,vec3(.15,1.,.81),.61)*silk*(outer?.64:.38);
            col+=.17*shine*band(h,.007);
        }
        // Parallax ridges, cloud banks, folded paper, or ink washes.
        for(int k=0;k<5;k++){
            float z=float(k)*.25;
            float x=v.x*(1.3+z)+z*shift+t*(.016+z*.034)+float(k)*12.43;
            float ridge=.43-.38*z+.074*sin(x*2.6)+.195*(mist(vec2(x*2.,z))-.4);
            if(theme==2) ridge+=.096*sqrt(max(0.,1.-pow(abs(fract(x*1.83)-.5)*2.,2.)))+.12;
            if(theme==4 || pixel) ridge+=.24*abs(fract(x*.58)-.5);
            if(theme==0||theme==3) ridge+=.026*(noise(vec2(x*32.,z))-.4);
            if(theme==6||pixel) ridge-=.186;
            float sd=v.y-ridge;
            float edge=theme==9 || theme==7 ?.033:.004;
            vec3 land=mix(mid,low,.25+.66*z);
            if(theme==2) land=mix(land,shine,.7-.48*z);
            if(theme==4) land*=.835+.19*step(.5,fract(x*.58));
            col=mix(col,land+.082*sin(8.*sd)+.12*shine*exp(-abs(sd)*12.),1.-smoothstep(-edge,edge,sd));
            col+=.18*shine*band(sd,.004)*(.5+.5*cos(t+x*2.));
        }
        if(pixel || theme==6){
            float h=max(.008,.31-y);
            vec2 grid=vec2(v.x/h,1./h*.55-t*.83);
            float lines=max(band(fract(grid.x)-.5,.044),band(fract(grid.y)-.5,.056));
            col=mix(col,low+mid*lines*(pixel?.73:.245),smoothstep(0.,.19,h));
        }
    }
    // Thin luminous orbital traces sweeping behind the physical model.
    for(int i=0;i<3;i++){
        float k=float(i);
        vec2 q=turn(.24*sin(t*.67+k*2.03)+k*.19-.23)*(p-vec2(0.,.44));
        q.y*=2.4+sin(k*1.57+t*.71);
        float ell=length(q)-(.595+k*.132+.025*sin(t*1.5+k));
        float a=atan(q.y,q.x)-t*(1.44+k*.44)-k*1.8;
        float head=pow(.5+.5*cos(a),44.);
        col+=shine*(band(ell,.004)*(.27+.17*cos(a))+head*(band(ell,.015)+band(ell,.074)*.41))*(.78+boost);
    }
    float patina=(hash(floor(uv*vec2(1680.,760.)))-.5)*.029;
    col+=shine*starfield((v+vec2(.037*t,-.052*t))*6.,t)*.91+patina;
    col=mix(col,low,.24*smoothstep(.58,1.,abs(uv.x-.5)*2.));
    color=vec4(col,1.);
}
