#version 330 core
flat in int kind;
flat in vec4 tint;
in vec2 q;
out vec4 color;
void main(){
    vec2 f=abs(q);
    float d=length(q);
    float a=1.-smoothstep(.04,1.,d);
    if(kind==1) a=1.-smoothstep(.58,1.,sqrt(f.x)+sqrt(f.y));
    if(kind==2) a=1.-smoothstep(.81,1.,f.x+q.y*q.y*4.);
    if(kind==3) a=1.-smoothstep(.88,1.,max(f.x,f.y*2.1));
    if(kind==4) a=step(max(f.x,f.y),.62);
    color=vec4(tint.rgb+(1.-smoothstep(.05,.47,d))*.52,a*tint.a);
}
