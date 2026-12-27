#version 330 core
uniform vec4 tempo;
uniform vec4 camera;
out vec2 q;
flat out vec4 tint;
flat out int kind;
float rnd(float n){return fract(sin(n*81.921+2.)*4758.512);}
void main(){
    int id=gl_InstanceID;
    float t=tempo.x, ar=tempo.z;
    float n=float(id), u=rnd(n+.4),v=rnd(n+.67),w=rnd(n+1.9);
    float time=camera.w;
    int theme=int(tempo.y);
    vec2 pos;
    float angle=t+u*6.28;
    float radius=.006+.014*w;
    float opacity=1.;
    kind=id%5==0?1:0;
    vec3 hue=mix(vec3(.63,1.,.94),vec3(1.,.83,.42),v);
    if(id<106){
        float life=fract(v+t*(.065+.14*w));
        pos=vec2(fract(u+t*.019)*ar-ar*camera.x+.068*sin(t+w*62.),life);
        opacity=sin(life*3.14)*(.66+.33*cos(u*38.+t*2.));
        if(theme==3||theme==0||theme==4){
            if(id%3==0){
                pos.y=1.-life;
                pos.x+=.15*sin(t*2.+n);
                hue=theme==3?mix(vec3(1.,.39,.053),vec3(1.,.88,.23),w):mix(vec3(.49,.92,.4),vec3(1.,.97,.64),w);
                kind=2;
                radius*=1.17;
            }
        }
        if(theme==8) kind=4;
    }else if(id<202){
        float h=mod(n-106.,32.)/32.;
        float phase=floor((n-106.)/32.);
        float travel=fract((t+.9*phase)*.30);
        pos=vec2((travel-.43)*ar*1.57-h*.42,.93-.31*travel+phase*.064+h*.064);
        radius=.0065*(1.-h);
        opacity=(1.-h)*.91;
        kind=0;
        hue=vec3(1.,.94,.73);
    }else{
        // Three timed bursts. Position and rotation are evaluated analytically.
        float cluster=mod(n,3.);
        float age=max(0.,time-.255*cluster);
        float life=clamp(age/(1.27+w*.84),0.,1.);
        float a=6.283*u;
        float speed=(.33+.85*v)*age/(1.+.42*age);
        pos=vec2(.48*(cluster-1.),.49+cluster*.092)+vec2(cos(a),sin(a))*speed;
        pos.y+=.59*age-.94*age*age;
        angle=age*9.+a;
        opacity=smoothstep(0.,.091,life)*(1.-smoothstep(.43,1.,life));
        radius=(.012+.014*w)*(1.-life*.42);
        hue=mix(vec3(.21,.92,1.),vec3(1.,.45,.13),w);
        if(id%3==0) hue=vec3(1.,.93,.26);
        kind=id%3==0?1:3;
    }
    q=vec2((gl_VertexID&1)*2-1,(gl_VertexID/2)*2-1);
    vec2 off=mat2(cos(angle),sin(angle),-sin(angle),cos(angle))*q*radius;
    tint=vec4(hue,opacity);
    gl_Position=vec4((pos+off)*2./vec2(ar,1.)+vec2(camera.x*2.-1.,-1.),0.,1.);
}
