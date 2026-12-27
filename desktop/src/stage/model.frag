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
void main(){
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
