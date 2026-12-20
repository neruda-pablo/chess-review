import asyncio, json, math, os
from contextlib import asynccontextmanager
from pathlib import Path

import chess
import chess.engine
import chess.pgn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse

app = FastAPI()
active = {"cancel": None, "engine": None}

@app.get("/")
async def home(): return FileResponse(Path(__file__).with_name("index.html"))

def parse_game(raw):
    if not isinstance(raw, str) or not raw.strip(): raise ValueError("Paste or upload a PGN first.")
    import io
    game = chess.pgn.read_game(io.StringIO(raw))
    moves = list(game.mainline_moves()) if game else []
    if game is None or game.errors or not moves:
        raise ValueError("No valid chess game found. Check the PGN movetext and try again.")
    return game, moves

def cp_score(score):
    if score.is_mate(): return 10000 if score.mate() > 0 else -10000
    return max(-10000, min(10000, score.score()))

def winpct(cp): return 50 + 50 * (2 / (1 + math.exp(max(-80,min(80,-.00368208*cp)))) - 1)

def heat(board, activity):
    control=[]; tension=[]
    for sq in chess.SQUARES:
        w=len(board.attackers(chess.WHITE,sq)); b=len(board.attackers(chess.BLACK,sq))
        control.append({"w":w,"b":b})
        piece=board.piece_at(sq); hanging=0
        if piece and piece.color != board.turn:
            own=len(board.attackers(piece.color,sq)); enemy=len(board.attackers(not piece.color,sq))
            hanging=2 if enemy and enemy>=own else 0
        kscore=0
        for color in (True,False):
            king=board.king(color)
            if king is not None and max(abs(chess.square_file(king)-chess.square_file(sq)),abs(chess.square_rank(king)-chess.square_rank(sq)))<=1:
                kscore=max(kscore, (b if color else w)*1.5)
        tension.append(round((min(w,b)*2 + hanging + kscore),2))
    return {"control":control,"tension":tension,"activity":activity[:]}

def legal_moves_map(board):
    moves={}
    for move in board.legal_moves:
        moves.setdefault(chess.square_name(move.from_square),[]).append(chess.square_name(move.to_square))
    return moves

def compute_king_pressure(board):
    weights={chess.QUEEN:4,chess.ROOK:3,chess.BISHOP:2,chess.KNIGHT:2,chess.PAWN:1,chess.KING:1}
    result={}
    directions=[(0,1),(0,-1),(1,0),(-1,0),(1,1),(1,-1),(-1,1),(-1,-1)]
    for color,key in ((chess.WHITE,"white"),(chess.BLACK,"black")):
        king=board.king(color)
        if king is None:
            result[key]={"king_sq":None,"ring":[],"xray_rays":[],"potential_squares":[],"danger_score":0,"safe_escapes":0}
            continue
        enemy=not color; kf,kr=chess.square_file(king),chess.square_rank(king)
        king_moves=board.copy(); king_moves.turn=color
        legal_king={m.to_square for m in king_moves.legal_moves if m.from_square==king}
        ring_squares=[king]+[chess.square(kf+df,kr+dr) for df,dr in directions if 0<=kf+df<8 and 0<=kr+dr<8]
        ring=[]; attack_weight=0; safe_escapes=0
        for sq in ring_squares:
            attackers=list(board.attackers(enemy,sq)); defenders=list(board.attackers(color,sq))
            if sq==king: defenders=[a for a in defenders if a!=king]
            else: defenders=[a for a in defenders if a!=king]
            weight=sum(weights.get(board.piece_type_at(a),1) for a in attackers)
            attacked=bool(attackers)
            if sq==king and board.is_attacked_by(enemy,king): status="check"
            elif attacked and (weight>=3 or len(attackers)>len(defenders)): status="danger"
            elif attacked: status="contested"
            elif sq!=king and sq in legal_king: status="safe"; safe_escapes+=1
            elif sq!=king and board.piece_at(sq) and board.piece_at(sq).color==color: status="blocked"
            else: status="safe" if sq in legal_king else "blocked"
            ring.append({"sq":sq,"enemy_attackers":len(attackers),"weight":weight,"friendly_defenders":len(defenders),"status":status})
            attack_weight+=weight
        xray=[]
        for df,dr in directions:
            f,r=kf+df,kr+dr; blockers=[]
            while 0<=f<8 and 0<=r<8:
                sq=chess.square(f,r); piece=board.piece_at(sq)
                if piece:
                    if piece.color==enemy and blockers and len(blockers)<=2:
                        diagonal=bool(df and dr); compatible=piece.piece_type==chess.QUEEN or (diagonal and piece.piece_type==chess.BISHOP) or (not diagonal and piece.piece_type==chess.ROOK)
                        if compatible:
                            xray.append({"from":sq,"to":king,"attacker_color":"b" if piece.color==chess.BLACK else "w","blockers":blockers[:],"piece":piece.symbol().lower()})
                    blockers.append(sq)
                    if len(blockers)>2: break
                f+=df; r+=dr
        potential=set()
        ring_set=set(ring_squares); ring_mask=sum(chess.BB_SQUARES[s] for s in ring_set)
        for sq,piece in board.piece_map().items():
            if piece.color!=enemy: continue
            if piece.piece_type==chess.KNIGHT:
                for target in board.attacks(sq):
                    if board.piece_at(target) and board.piece_at(target).color==enemy: continue
                    hits=(chess.BB_KNIGHT_ATTACKS[target]&ring_mask).bit_count()
                    if chess.BB_SQUARES[king]&chess.BB_KNIGHT_ATTACKS[target] or hits>=2: potential.add(target)
            elif piece.piece_type==chess.PAWN:
                dist=max(abs(chess.square_file(sq)-kf),abs(chess.square_rank(sq)-kr))
                toward=(chess.square_rank(sq)-kr)*(1 if enemy==chess.BLACK else -1)
                if 2<=dist<=3 and toward>0:
                    potential.add(sq)
                    step=-1 if enemy==chess.BLACK else 1
                    for n in (1,2):
                        nr=chess.square_rank(sq)+step*n
                        if 0<=nr<8:
                            target=chess.square(chess.square_file(sq),nr)
                            if board.piece_at(target): break
                            potential.add(target)
        front_step=1 if color==chess.WHITE else -1
        enemy_major=any(p.color==enemy and p.piece_type in (chess.ROOK,chess.QUEEN) and chess.square_file(s)==kf and (chess.square_rank(s)-kr)*front_step>0 for s,p in board.piece_map().items())
        if enemy_major:
            for n in (1,2,3):
                rank=kr+front_step*n
                if 0<=rank<8:
                    sq=chess.square(kf,rank)
                    if board.piece_at(sq): break
                    potential.add(sq)
        danger=min(100,round(min(45,attack_weight*6)+max(0,8-safe_escapes)*3+min(24,len(xray)*8)+min(15,len(potential)*1.5)))
        result[key]={"king_sq":king,"ring":ring,"xray_rays":xray,"potential_squares":sorted(potential),"danger_score":danger,"safe_escapes":safe_escapes}
    return result

async def events(game, moves, depth, cancel):
    engine=None; items=[]
    total=len(moves); analysis_count=total+1; h=game.headers
    meta={k:h.get(k,default) for k,default in [("White","White"),("Black","Black"),("WhiteElo","—"),("BlackElo","—"),("Result","*"),("Date","????.??.??"),("ECO","—"),("Termination","")]}
    meta["total_plies"]=total
    def done_event():
        white=[x["accuracy"] for x in items if x["ply"] and x["turn"]=="w"]
        black=[x["accuracy"] for x in items if x["ply"] and x["turn"]=="b"]
        wa=round(sum(white)/len(white),1) if white else 100
        ba=round(sum(black)/len(black),1) if black else 100
        return "data: "+json.dumps({"type":"done","meta":meta,"metadata":meta,"total_plies":total,"white_accuracy":wa,"black_accuracy":ba,"accuracy":{"white":wa,"black":ba}},separators=(",",":"))+"\n\n"
    try:
        yield "data: "+json.dumps({"type":"meta","meta":meta,"total_plies":total},separators=(",",":"))+"\n\n"
        engine=await asyncio.to_thread(chess.engine.SimpleEngine.popen_uci, os.environ.get("STOCKFISH_BIN","stockfish"))
        active["engine"]=engine
        await asyncio.to_thread(engine.configure,{"Threads":4,"Hash":256})
        board=game.board(); replay=game.board(); move_meta=[]
        for move in moves:
            move_meta.append((replay.fullmove_number,"w" if replay.turn == chess.WHITE else "b"))
            replay.push(move)
        activity=[0]*64; items=[]; prevbest=None; prevcp=None
        for i in range(analysis_count):
            if cancel.is_set(): return
            fen=board.fen()
            info={}; pv=[]; mate=None
            try:
                info=await asyncio.to_thread(engine.analyse,board,chess.engine.Limit(depth=depth,time=0.5))
                if isinstance(info,list): info=info[0]
                score=info["score"].white(); cp=cp_score(score); mate=score.mate()
                pvboard=board.copy()
                for m in info.get("pv",[])[:5]:
                    try: pv.append(pvboard.san(m)); pvboard.push(m)
                    except Exception: break
            except Exception as e:
                yield "data: "+json.dumps({"type":"error","error":f"Ply {i}: {e}"})+"\n\n"
                cp=prevcp if prevcp is not None else 0; info={}; pv=[]; mate=None
            played=None; san=""; uci=""; mover=None; move_number=board.fullmove_number; cls="Best"; loss=0; acc=100
            if i:
                played=moves[i-1]; move_number,mover=move_meta[i-1]
                before=board.copy(); before.pop(); san=before.san(played); uci=played.uci()
                old=prevcp if prevcp is not None else cp; moverold=winpct(old if mover == "w" else -old); movernew=winpct(cp if mover == "w" else -cp)
                loss=max(0,moverold-movernew); cls=("Best" if uci==prevbest or loss<=.5 else "Excellent" if loss<=2 else "Good" if loss<=5 else "Inaccuracy" if loss<=10 else "Mistake" if loss<=20 else "Blunder")
                acc=max(0,min(100,103.1668*math.exp(-.04354*loss)-3.1669))
                for sq in range(64):
                    if board.piece_at(sq): activity[sq]+=1
                    activity[sq]+=len(board.attackers(True,sq))+len(board.attackers(False,sq))
            pv_moves=info.get("pv",[]) if isinstance(info,dict) else []
            item={"fen":fen,"san":san,"uci":uci,"ply":i,"move_number":move_number,"turn":mover or ("w" if board.turn == chess.WHITE else "b"),"eval_cp":cp,"mate":mate,"best_uci":pv_moves[0].uci() if pv_moves else None,"pv":pv,"classification":cls,"win_loss":round(loss,2),"accuracy":round(acc,1),"heatmap":heat(board,activity),"king_pressure":compute_king_pressure(board),"legal_moves":legal_moves_map(board)}
            items.append(item); prevbest=item["best_uci"]; prevcp=cp
            yield "data: "+json.dumps({"type":"ply","index":i,"total":total,"item":item},separators=(",",":"))+"\n\n"
            if i<len(moves): board.push(moves[i])
        yield done_event()
    except Exception as e:
        if not cancel.is_set():
            yield "data: "+json.dumps({"type":"error","error":str(e)})+"\n\n"
            yield done_event()
    finally:
        if engine:
            try: await asyncio.to_thread(engine.quit)
            except Exception: pass
        if active.get("cancel") is cancel: active.update(cancel=None,engine=None)

@app.post("/api/analyze")
async def analyze(request: Request):
    try: data=await request.json(); game,moves=parse_game(data.get("pgn","")); depth=max(1,min(30,int(data.get("depth",14))))
    except (ValueError,TypeError,json.JSONDecodeError) as e: return JSONResponse({"error":str(e)},status_code=400)
    if active.get("cancel"):
        active["cancel"].set()
        if active.get("engine"):
            try: await asyncio.to_thread(active["engine"].quit)
            except Exception: pass
    cancel=asyncio.Event(); active["cancel"]=cancel
    async def stream():
        async for part in events(game,moves,depth,cancel):
            if await request.is_disconnected(): cancel.set(); break
            yield part
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@app.post("/api/legal")
async def legal(request: Request):
    try:
        data=await request.json(); board=chess.Board(data.get("fen", ""))
        if not board.is_valid(): raise ValueError("Invalid chess position.")
        return {"legal_moves":legal_moves_map(board)}
    except Exception as e:
        return JSONResponse({"error":str(e)},status_code=400)

@app.post("/api/explore")
async def explore(request: Request):
    try:
        data=await request.json(); board=chess.Board(data.get("fen", ""))
        if not board.is_valid(): raise ValueError("Invalid chess position.")
        move=chess.Move.from_uci(data.get("move_uci", ""))
        if move not in board.legal_moves: raise ValueError("Illegal move.")
        mover=board.turn; san=board.san(move); prev_cp=int(data.get("prev_eval_cp",0)); prev_best=data.get("prev_best_uci")
        depth=max(1,min(30,int(data.get("depth",16))))
        board.push(move)
    except Exception as e:
        return JSONResponse({"error":str(e)},status_code=400)
    def evaluate():
        engine=chess.engine.SimpleEngine.popen_uci(os.environ.get("STOCKFISH_BIN","stockfish"))
        try:
            engine.configure({"Threads":4,"Hash":256})
            info=engine.analyse(board,chess.engine.Limit(depth=depth,time=0.6))
            score=info["score"].white(); cp=cp_score(score); mate=score.mate(); pv=[]; pvboard=board.copy()
            for candidate in info.get("pv",[])[:5]:
                try: pv.append(pvboard.san(candidate)); pvboard.push(candidate)
                except Exception: break
            old=winpct(prev_cp if mover else -prev_cp); new=winpct(cp if mover else -cp); loss=max(0,old-new)
            cls=("Best" if move.uci()==prev_best or loss<=.5 else "Excellent" if loss<=2 else "Good" if loss<=5 else "Inaccuracy" if loss<=10 else "Mistake" if loss<=20 else "Blunder")
            accuracy=max(0,min(100,103.1668*math.exp(-.04354*loss)-3.1669))
            return {"fen":board.fen(),"san":san,"uci":move.uci(),"ply":0,"move_number":board.fullmove_number-(1 if mover else 0),"turn":"w" if mover else "b","eval_cp":cp,"mate":mate,"best_uci":info.get("pv",[None])[0].uci() if info.get("pv") else None,"pv":pv,"classification":cls,"win_loss":round(loss,2),"accuracy":round(accuracy,1),"heatmap":heat(board,[0]*64),"king_pressure":compute_king_pressure(board),"legal_moves":legal_moves_map(board)}
        finally:
            engine.quit()
    try:
        return await asyncio.to_thread(evaluate)
    except Exception as e:
        return JSONResponse({"error":str(e)},status_code=500)
