"""VibeAI multi-model Images API. Submit once; poll only by task id."""
import argparse
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path
from urllib.request import urlopen

from image_client import (ConfigError, ImageClient, SkillError, inspect_image, load_config,
                          new_client_request_id, print_json, public_error, read_upload,
                          save_response_images, validate_model)

ALIASES = {"banana": "nano-banana-3", "香蕉": "nano-banana-3", "nb3": "nano-banana-3",
           "banana3": "nano-banana-3", "香蕉3": "nano-banana-3", "banana2": "nano-banana-2",
           "香蕉2": "nano-banana-2", "bananapro": "nano-banana-pro", "香蕉pro": "nano-banana-pro"}


def run(args):
    if args.reference:
        with urlopen('https://vibeai.tech/api/v1/pages/tutorial/images.md', timeout=15) as response:
            return {"reference": response.read(512000).decode()}
    if not args.dry_run:
        client = ImageClient(replace(load_config(args.config), timeout_seconds=args.timeout))
        if args.models:
            return client.image_api('/images/models')[0]
    task = args.task_id
    files = []
    request_id = new_client_request_id()
    payload = {}
    if not task:
        if not args.model or not args.prompt:
            raise ConfigError('Provide --model and --prompt')
        model = ALIASES.get(args.model.lower().replace(' ', ''), validate_model(args.model))
        payload = json.loads(args.params)
        if not isinstance(payload, dict) or {'model','prompt','n','stream','size','aspect_ratio'} & payload.keys():
            raise ConfigError('Use dedicated flags for model, prompt, count, size, ratio and stream')
        payload.update(model=model, prompt=args.prompt, n=1)
        if model == 'nano-banana-3' and payload.get('task') == 'upscale':
            target = args.tier or payload.get('resolution') or payload.get('image_size')
            if not args.image or str(target).upper() not in ('2K', '4K', '8K'):
                raise ConfigError('Banana 3 upscale requires --image and a target tier of 2K, 4K or 8K')
        if args.tier:
            payload['size'] = args.tier
        if args.aspect_ratio:
            if not re.fullmatch(r'[1-9]\d*:[1-9]\d*', args.aspect_ratio):
                raise ConfigError('Use a W:H aspect ratio')
            payload['aspect_ratio'] = args.aspect_ratio
        if args.mask and not args.image:
            raise ConfigError('Mask requires an input image')
        if args.image:
            files = [('image[]' if len(args.image)>1 else 'image', path) for path in args.image]
            if args.mask:
                source, mask = [inspect_image(read_upload(path)[1]) for path in (args.image[0],args.mask)]
                if (source.width,source.height)!=(mask.width,mask.height):
                    raise ConfigError('Mask dimensions must match first input')
                files.append(('mask',args.mask))
        path = '/images/edits' if files else '/images/generations'
        if args.submit:
            path += '/async'
        if args.dry_run:
            return {'path':path,'payload':payload,'files':[name for name,_ in files]}
        models = client.image_api('/images/models')[0]['data']
        if not any(item['id']==model for item in models):
            raise ConfigError('Model is not available for this key')
        if args.stream:
            payload['stream'] = True
            if files:
                fields = {k:v if isinstance(v,str) else json.dumps(v) for k,v in payload.items()}
                result = client.edit_stream(fields,files,client_request_id=request_id)
            else:
                result = client.generate_stream(payload,client_request_id=request_id)
            data, headers = result.response, result.headers
        else:
            data, headers = client.image_api(path,payload,files,request_id)
        if args.submit:
            task = data['task_id']
            print_json({'task_id':task,'client_request_id':request_id},stream=sys.stderr)
    if task:
        if not re.fullmatch(r'[a-zA-Z0-9_-]+',task):
            raise ConfigError('Invalid task id')
        deadline = time.monotonic()+args.timeout
        while True:
            status, headers = client.image_api('/images/tasks/'+task)
            if status['status']=='completed':
                data = status.get('result') or {'data':[{'url':status['image_url']}]}
                break
            if status['status']!='processing' or time.monotonic()>=deadline:
                return {'task_id':task,'status':status['status'],'error':status.get('error')}
            time.sleep(3)
    images = save_response_images(client,data,args.output_dir or client.config.output_dir,
                                  'edit' if files else 'generate',protected_paths=[p for _,p in files])
    if payload.get('model','').startswith('nano-banana'):
        for image in images:
            area = image['width']*image['height']
            image['actual_tier'] = next((f'{k}K' for k in (1,2,4) if area <= (1024*k)**2),'8K')
    match = len(images)==1
    if args.aspect_ratio:
        w,h = map(int,args.aspect_ratio.split(':'))
        match = match and abs(images[0]['width']*h/(images[0]['height']*w)-1)<0.01
    return {'model':payload.get('model',data.get('model')), 'images':images, 'task_id':task,
            'requested_size':args.tier,'status':'completed' if match else 'mismatch',
            'request_id':headers.get('x-request-id'),'client_request_id':request_id}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    for flag in ('models','reference','submit','stream','dry-run'):
        mode.add_argument('--'+flag,action='store_true')
    mode.add_argument('--task-id')
    for flag in ('model','prompt','tier','aspect-ratio','config','output-dir'):
        parser.add_argument('--'+flag)
    parser.add_argument('--params',default='{}')
    parser.add_argument('--image',type=Path,action='append')
    parser.add_argument('--mask',type=Path)
    parser.add_argument('--timeout',type=int,default=900)
    try:
        report = run(parser.parse_args())
        print_json(report)
        sys.exit(int(report.get('status','completed')!='completed'))
    except (SkillError,ValueError,OSError) as exc:
        print_json(public_error(exc))
        sys.exit(1)
