#version 330 core
in vec3 N,P,rest,lightPos;
flat in vec3 base,finish;
flat in float peel;
uniform sampler2D shade;
uniform vec3 eye;
uniform vec4 pulse; // time, jump, energy, theme
out vec4 color;
float noise(vec3 p){
    p=fract(p*.1031);p+=dot(p,p.yzx+33.33);
    return fract((p.x+p.y)*p.z);
}
float visibility(float ndl){
    float occlusion=0.;
    for(int y=-1;y<=1;y++)
        for(int x=-1;x<=1;x++)
            occlusion+=smoothstep(.0001,.003,lightPos.z-texture(shade,lightPos.xy+vec2(x,y)/1024.).r-.00085-.0018*(1.-ndl));
    return 1.-occlusion/9.;
}
// Tags 2 through 11 belong to the Citrus model. Keep the original lighting on scenery.
vec3 citrus(){
    vec3 n=normalize(N), v=normalize(eye-P), l=normalize(vec3(-3.7,-4.6,7.));
    int m=int(peel+.5);
    float ndl=max(0.,dot(n,l)), up=clamp(n.z*.5+.5,0.,1.);
    float rim=pow(1.-clamp(dot(n,v),0.,1.),3.2);
    float soft=visibility(ndl);
    float ground=smoothstep(.57,.92,P.z);
    vec3 pigment=base;
    if (m==2) {
        float y=smoothstep(.74,2.16,rest.z);
        pigment=mix(vec3(.985,.455,.042),
                    vec3(1.,.595,.06),y);
    }
    if (m==3) pigment=mix(vec3(1.,.48,.052),vec3(1.,.626,.087),up);
    if (m==4) pigment*=.88+.14*clamp(n.z+1.,0.,1.8);
    vec3 diffuse=mix(vec3(.67,.476,.361),vec3(.71,.747,.721),up)
               +vec3(.51,.446,.395)*ndl+max(0.,n.x)*vec3(.31,.27,.256);
    diffuse*=mix(.76,1.,soft)*mix(.78,1.,ground);
    vec3 lit=pigment*sqrt(diffuse);
    if (m==6 || m==11 || m==10) lit=mix(lit,pigment,.75);
    if (m==7) lit+=vec3(.17,.155,.14)*pow(max(0.,dot(n,normalize(l+v))),21.);
    if (m==9) lit=vec3(1.,.996,.967);
    if (m>=2 && m<=5) {
        float grain=noise(floor(rest*487.))-.5;
        float back=smoothstep(-.47,1.,dot(n,normalize(vec3(-.77,.15,.62))));
        lit+=vec3(.024,.021,.018)*grain;
        lit+=vec3(1.,.95,.74)*rim*(.065+.49*back);
    }
    return lit;
}
void main(){
    if (peel>1.5) {color=vec4(citrus(),1.);return;}
    float t=pulse.x, energy=pulse.z;
    vec3 n=normalize(N);
    vec3 v=normalize(eye-P);
    vec3 l=normalize(vec3(-3.7,-4.6,7.));
    vec3 h=normalize(v+l);
    float metal=finish.x, rough=finish.y;
    float nl=max(0.,dot(l,n));
    float nv=clamp(dot(n,v),0.,1.);
    float rim=pow(1.-nv,2.8);
    float shadow=visibility(nl);
    if (peel>.5) shadow=mix(shadow,1.,.6);
    float bounce=clamp(n.z*.5+.5,0.,1.);
    float ao=1.-.54*exp(-3.7*dot(P.xy,P.xy)-pulse.y*3.)*(1.-smoothstep(.47,.63,P.z));
    vec3 albedo=base*base;
    if(peel>.5){
        // Microsurface of the orange in its own rest coordinates.
        vec3 q=(rest-vec3(0.,-.13,1.38))*81.;
        float dimples=(1.-smoothstep(.04,.3,length(fract(q)-.5)))*noise(floor(q));
        albedo=mix(vec3(1.,.123,.009),vec3(1.,.45,.035),bounce)*(1.-.105*dimples);
        rough+=.25*dimples;
    }
    vec3 env=mix(vec3(.66,.39,.21),vec3(.49,.78,1.),bounce);
    vec3 key=vec3(1.03,.98,.91);
    vec3 light=env*.54+key*(.14+.95*nl)*(.22+.78*shadow);
    vec3 reflectDir=reflect(-v,n);
    float softbox=smoothstep(.65,1.,reflectDir.z)*(.59+.29*cos(reflectDir.y*6.+t));
    float rimbar=pow(max(0.,dot(normalize(vec3(.78,.32,.52)),reflectDir)),22.);
    float gloss=pow(max(0.,dot(h,n)),mix(152.,14.,rough))*shadow;
    vec3 enamel=albedo*light*ao;
    vec3 tint=mix(vec3(.93,.99,1.),base,metal);
    vec3 spec=tint*(gloss*(.86-.72*rough)+(.08+.53*metal)*softbox+.56*rimbar);
    vec3 edge=mix(vec3(1.,.75,.41),vec3(.33,.98,1.),smoothstep(-1.,1.,n.x));
    float chase=.63+.35*sin(atan(P.y,P.x)*5.-t*4.+P.z*2.);
    vec3 rgb=enamel+spec+rim*edge*(.37+.37*energy)+base*finish.z*(.42+chase+energy);
    rgb+=vec3(1.,.92,.68)*pow(max(0.,dot(n,normalize(vec3(sin(t*1.6),-.35,.55)))),52.)*(.09+energy*.35);
    // Soft shoulder preserves distinct whites in the enamel and the speculars.
    color=vec4(sqrt(max(rgb/(1.+.22*rgb),vec3(0.))),1.);
}
