import numpy as np
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

def vectors(rows):
    return [[r['right_rate'],r['left_rate'],r['pause']] for r in rows]

def calculate(data):
    candidates=data['archive']
    x_train,x_hold=train_test_split(candidates,test_size=1/3,random_state=24,
                                  stratify=[r['pattern'] for r in candidates])
    scaler=StandardScaler().fit(vectors(x_train))
    model=LinearDiscriminantAnalysis(n_components=2)
    model.fit(scaler.transform(vectors(x_train)),[r['pattern'] for r in x_train])
    query=scaler.transform(vectors([data['target']]))
    scores=model.predict_proba(query)[0]
    return {'label':str(model.classes_[np.argmax(scores)]),'confidence':round(float(max(scores)),4),
            'coordinates':model.transform(query)[0].round(4).tolist(),
            'holdout_accuracy':round(float(model.score(scaler.transform(vectors(x_hold)),
                                          [r['pattern'] for r in x_hold])),4),'held_out':len(x_hold)}


def calculate_lesson(data):
    """同一节课用同一个模型：在同架已对拍样段上拟合一次，再给所有待对拍样段判纹样。"""
    archive = data['archive']
    targets = data['targets']
    x_train = vectors(archive)
    y_train = [r['pattern'] for r in archive]
    scaler = StandardScaler().fit(x_train)
    model = LinearDiscriminantAnalysis(n_components=2)
    model.fit(scaler.transform(x_train), y_train)
    holdout_accuracy = None
    if len(archive) >= 6 and len(set(y_train)) >= 2:
        try:
            x_fit, x_hold = train_test_split(archive, test_size=1/3, random_state=24,
                                            stratify=y_train)
            hold_scaler = StandardScaler().fit(vectors(x_fit))
            hold_model = LinearDiscriminantAnalysis(n_components=2)
            hold_model.fit(hold_scaler.transform(vectors(x_fit)),
                           [r['pattern'] for r in x_fit])
            holdout_accuracy = round(float(hold_model.score(
                hold_scaler.transform(vectors(x_hold)),
                [r['pattern'] for r in x_hold])), 4)
        except ValueError:
            holdout_accuracy = None
    predictions = []
    if targets:
        queries = scaler.transform(vectors(targets))
        probs = model.predict_proba(queries)
        for target, scores in zip(targets, probs):
            predictions.append({
                'segment': target['code'],
                'label': str(model.classes_[int(np.argmax(scores))]),
                'confidence': round(float(max(scores)), 4),
            })
    return {'predictions': predictions, 'holdout_accuracy': holdout_accuracy,
            'training_size': len(archive), 'target_count': len(targets)}
