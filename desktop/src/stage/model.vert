#version 330 core
layout(location=0) in vec3 pos;
layout(location=1) in vec3 normal;
layout(location=2) in vec3 paint;
layout(location=3) in vec3 material;
layout(location=4) in vec2 tag;
uniform mat4 joints[18];
uniform mat4 vp;
uniform mat4 sun;
out vec3 N, P, rest, lightPos;
flat out vec3 base, finish;
flat out float peel;
void main(){
    mat4 m=joints[int(tag.x)];
    vec4 p=m*vec4(pos,1.);
    gl_Position=vp*p;
    P=p.xyz;
    rest=pos;
    N=mat3(m)*normal;
    lightPos=(sun*p).xyz*.5+.5;
    base=paint;
    finish=material;
    peel=tag.y;
}
